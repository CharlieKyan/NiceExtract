"""只运行离线示例。无需密钥，不调用在线模型。"""
import json
from pathlib import Path

from niceextract_bridge import ReplayBackend, extract_table


def main():
    folder = Path(__file__).resolve().parent / "example"
    text = (folder / "input.md").read_bytes().decode("utf-8")
    task = json.loads((folder / "task.json").read_bytes())
    replies = json.loads((folder / "replay.json").read_bytes())
    result = extract_table(text, task, backend=ReplayBackend(replies), max_calls=len(replies))
    expected = json.loads((folder / "expected.json").read_bytes())
    if result != expected:
        raise SystemExit("离线结果与 example/expected.json 不符，请检查原文换行、任务配置和安装版本。")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
