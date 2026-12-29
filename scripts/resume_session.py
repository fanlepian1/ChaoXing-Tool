"""在同一分支的两轮 Actions 之间传递登录会话，禁止传递密码。"""

import json
import os
import secrets
import sys
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

SETTINGS = ("CHAOXING_COURSE_LIST", "CHAOXING_TIKU_SUBMIT")
MAX_AGE = 24 * 60 * 60


def transfer(operation: str) -> None:
    env = os.environ
    cipher = Fernet(env["CHAOXING_RESUME_KEY"].encode("ascii"))
    session = Path(env["RUNNER_TEMP"]) / "cx-session.bin"
    cookies = Path("cookies.txt")
    scope = [env["GITHUB_REPOSITORY"], env["GITHUB_REF"]]

    if operation == "save":
        value = cookies.read_text(encoding="utf-8").strip()
        if not any(pair.strip().startswith("_uid=") and pair.split("=", 1)[1] for pair in value.split(";")):
            raise ValueError("缺少登录标识")
        state = {
            "scope": scope,
            "source": env["GITHUB_RUN_ID"] + "-" + env["GITHUB_RUN_ATTEMPT"],
            "cookies": value,
            "settings": {name: env.get(name, "") for name in SETTINGS},
        }
        session.write_bytes(cipher.encrypt(json.dumps(state).encode()))
    elif operation == "restore":
        data = json.loads(cipher.decrypt(session.read_bytes(), ttl=MAX_AGE))
        if data["scope"] != scope or data["source"] != env["CHAOXING_RESUME_FROM"]:
            raise ValueError("任务来源不匹配")
        # 只将选课和提交设置传给后续步骤，Cookie 保留在临时 runner 的本地文件。
        with open(env["GITHUB_ENV"], "a", encoding="utf-8") as stream:
            for name in SETTINGS:
                delimiter = secrets.token_hex(16)
                stream.write(f"{name}<<{delimiter}\n{data['settings'][name]}\n{delimiter}\n")
        cookies.write_text(data["cookies"], encoding="utf-8")
        session.unlink()
    else:
        raise ValueError("未知操作")


if __name__ == "__main__":
    try:
        transfer(sys.argv[1])
    except (OSError, KeyError, ValueError, InvalidToken):
        sys.exit("续跑会话缺失、过期或校验失败，请检查 CHAOXING_RESUME_KEY 并重新发起任务。")
