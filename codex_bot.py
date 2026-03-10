import os
import time
import shlex
import logging
import subprocess
from typing import List, Optional

import requests
from requests.exceptions import ReadTimeout, RequestException

# =========================
# 환경 변수
# =========================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ALLOWED_CHAT_ID = os.getenv("ALLOWED_CHAT_ID", "").strip()  # 비워두면 제한 없음
WSL_DISTRO = os.getenv("WSL_DISTRO", "Ubuntu").strip()
WORKDIR = os.getenv("WORKDIR", "/mnt/c/Users/USER/Desktop/dev/0000.PRIVATE").strip()

# Codex 실행 timeout (초)
CODEX_TIMEOUT = int(os.getenv("CODEX_TIMEOUT", "300"))

# Telegram 관련 설정
TELEGRAM_BASE_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"
TELEGRAM_POLL_TIMEOUT = 10          # Telegram 서버가 대기할 시간
HTTP_REQUEST_TIMEOUT = 15           # requests가 기다릴 시간 (poll timeout보다 길어야 함)
TELEGRAM_MESSAGE_LIMIT = 3900       # 안전하게 4000 미만으로 자름

# read-only 분석 모드 강제 프롬프트
READ_ONLY_PREFIX = (
    "You are running in read-only analysis mode. "
    "Do not modify files, do not delete anything, do not run destructive commands, "
    "do not deploy, do not push, do not edit source files. "
    "Only inspect and explain.\n\n"
    "User request:\n"
)

# =========================
# 로깅 설정
# =========================
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger(__name__)

offset: Optional[int] = None


# =========================
# 유틸
# =========================
def validate_env() -> None:
    if not BOT_TOKEN:
        raise ValueError("BOT_TOKEN 환경변수가 비어 있습니다.")

    if not TELEGRAM_BASE_URL.startswith("https://api.telegram.org/bot"):
        raise ValueError("BOT_TOKEN 값이 올바르지 않습니다.")


def is_allowed_chat(chat_id: int) -> bool:
    if not ALLOWED_CHAT_ID:
        return True
    return str(chat_id) == ALLOWED_CHAT_ID


def split_message(text: str, limit: int = TELEGRAM_MESSAGE_LIMIT) -> List[str]:
    if not text:
        return ["(empty)"]

    chunks = []
    for i in range(0, len(text), limit):
        chunks.append(text[i:i + limit])
    return chunks


# =========================
# Telegram API
# =========================
def get_updates(current_offset: Optional[int] = None) -> list:
    url = f"{TELEGRAM_BASE_URL}/getUpdates"
    params = {"timeout": TELEGRAM_POLL_TIMEOUT}
    if current_offset is not None:
        params["offset"] = current_offset

    try:
        response = requests.get(url, params=params, timeout=HTTP_REQUEST_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
        return payload.get("result", [])

    except ReadTimeout:
        # long polling에서 메시지가 없을 때 자연스럽게 발생 가능
        return []

    except RequestException as e:
        logger.error("Telegram getUpdates 오류: %s", e)
        return []


def send_message(chat_id: int, text: str) -> None:
    url = f"{TELEGRAM_BASE_URL}/sendMessage"
    chunks = split_message(text)

    for chunk in chunks:
        try:
            response = requests.post(
                url,
                json={"chat_id": chat_id, "text": chunk},
                timeout=20
            )
            response.raise_for_status()
        except RequestException as e:
            logger.error("Telegram sendMessage 오류: %s", e)


# =========================
# Codex / WSL 실행
# =========================
def run_wsl_command(command: str, timeout: int = 30) -> str:
    """
    WSL 내부 bash -lc로 명령 실행
    """
    result = subprocess.run(
        ["wsl.exe", "-d", WSL_DISTRO, "--", "bash", "-lc", command],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout
    )

    stdout = (result.stdout or "").strip()
    stderr = (result.stderr or "").strip()

    if result.returncode == 0:
        return stdout or "(정상 실행, 출력 없음)"

    return (
        f"[exit code: {result.returncode}]\n\n"
        f"STDOUT:\n{stdout or '(none)'}\n\n"
        f"STDERR:\n{stderr or '(none)'}"
    )


def get_status() -> str:
    workdir_q = shlex.quote(WORKDIR)

    cmd = (
        f"cd {workdir_q} && "
        f"echo '[pwd]' && pwd && "
        f"echo '\n[which codex]' && which codex && "
        f"echo '\n[codex --version]' && codex --version"
    )

    try:
        return run_wsl_command(cmd, timeout=30)
    except subprocess.TimeoutExpired:
        return "status 확인 중 timeout 발생"
    except Exception as e:
        logger.exception("get_status 예외")
        return f"status 확인 중 예외 발생: {e}"


def run_codex(user_prompt: str) -> str:
    safe_prompt = READ_ONLY_PREFIX + user_prompt.strip()

    prompt_q = shlex.quote(safe_prompt)
    workdir_q = shlex.quote(WORKDIR)

    cmd = f"cd {workdir_q} && codex {prompt_q}"

    try:
        return run_wsl_command(cmd, timeout=CODEX_TIMEOUT)
    except subprocess.TimeoutExpired:
        return f"Codex 실행 timeout ({CODEX_TIMEOUT}초 초과)"
    except Exception as e:
        logger.exception("run_codex 예외")
        return f"Codex 실행 중 예외 발생: {e}"


# =========================
# 메시지 처리
# =========================
def handle_message(chat_id: int, text: str) -> None:
    logger.info("수신 chat_id=%s text=%s", chat_id, text)

    if not is_allowed_chat(chat_id):
        send_message(chat_id, "권한 없음")
        return

    text = text.strip()

    if text == "/start":
        send_message(
            chat_id,
            "명령어:\n"
            "/ping\n"
            "/status\n"
            "/ask 질문내용\n\n"
            "예시:\n"
            "/ask 현재 프로젝트 구조를 5줄로 설명해줘"
        )
        return

    if text == "/ping":
        send_message(chat_id, "pong")
        return

    if text == "/status":
        send_message(chat_id, get_status())
        return

    if text.startswith("/ask "):
        prompt = text[5:].strip()

        if not prompt:
            send_message(chat_id, "질문을 같이 보내주세요. 예: /ask 현재 gradle 오류 원인 설명")
            return

        send_message(chat_id, "Codex 실행 중...")
        output = run_codex(prompt)
        send_message(chat_id, output)
        return

    if text == "/ask":
        send_message(chat_id, "질문을 같이 보내주세요. 예: /ask 현재 gradle 오류 원인 설명")
        return

    send_message(chat_id, "알 수 없는 명령입니다. /start 를 입력해보세요.")


# =========================
# 메인 루프
# =========================
def main() -> None:
    global offset

    validate_env()
    logger.info("bot started")
    logger.info("WSL_DISTRO=%s", WSL_DISTRO)
    logger.info("WORKDIR=%s", WORKDIR)
    logger.info("ALLOWED_CHAT_ID=%s", ALLOWED_CHAT_ID or "(not set)")

    while True:
        try:
            updates = get_updates(offset)

            for update in updates:
                offset = update["update_id"] + 1

                message = update.get("message", {})
                chat = message.get("chat", {})
                chat_id = chat.get("id")
                text = message.get("text", "")

                if not chat_id or not text:
                    continue

                handle_message(chat_id, text)

        except KeyboardInterrupt:
            logger.info("bot stopped by user")
            break

        except Exception as e:
            logger.exception("main loop 예외: %s", e)
            time.sleep(2)


if __name__ == "__main__":
    main()
