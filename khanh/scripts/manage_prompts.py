"""Quản lý prompt version và label trên Langfuse theo docs/PROMPT_VERSIONING.md.

    python scripts/manage_prompts.py seed                  # tạo v1 (baseline+production) và v2 (candidate)
    python scripts/manage_prompts.py list                  # xem version đang gắn từng label
    python scripts/manage_prompts.py promote 2             # chuyển label production sang version 2
    python scripts/manage_prompts.py rollback 1            # trả label production về version 1

Langfuse không cho sửa label của một version đã tạo qua API create_prompt, nên
promote/rollback được thực hiện bằng cách tạo lại prompt với đúng nội dung của
version đích và gắn label mong muốn. Lịch sử version vẫn giữ nguyên, đúng tinh
thần audit của lab.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.cli import configure_utf8_stdio
from app.prompt_management import DEFAULT_PROMPT_TEMPLATE
from app.tracing import get_langfuse_client, tracing_enabled

# v2 chỉ khác v1 một chút về format và độ dài yêu cầu. Lab không chấm prompt nào
# hay hơn, nên thay đổi giữ ở mức tối thiểu để dễ so hai trace.
CANDIDATE_TEMPLATE = (
    "Feature={{feature}}\n"
    "Docs={{docs}}\n"
    "Question={{message}}\n"
    "Answer in at most three sentences and cite the docs you used."
)


def _prompt_name() -> str:
    return os.getenv("LANGFUSE_PROMPT_NAME", "day13-chat")


def _require_langfuse() -> object:
    if not tracing_enabled():
        raise SystemExit(
            "Langfuse chưa cấu hình. Cần LANGFUSE_PUBLIC_KEY và LANGFUSE_SECRET_KEY trong .env."
        )
    return get_langfuse_client()


def cmd_seed(client, name: str) -> int:
    """Tạo v1 (baseline + production) rồi v2 (candidate)."""
    v1 = client.create_prompt(
        name=name,
        type="text",
        prompt=DEFAULT_PROMPT_TEMPLATE,
        labels=["baseline", "production"],
    )
    print(f"v{v1.version} <- labels baseline, production")

    v2 = client.create_prompt(
        name=name,
        type="text",
        prompt=CANDIDATE_TEMPLATE,
        labels=["candidate"],
    )
    print(f"v{v2.version} <- label candidate")
    return 0


def cmd_list(client, name: str) -> int:
    """In version đang gắn với từng label."""
    for label in ("production", "baseline", "candidate"):
        try:
            prompt = client.get_prompt(name, label=label, cache_ttl_seconds=0)
        except Exception as exc:  # label chưa tồn tại là trạng thái hợp lệ
            print(f"{label:<12} -> chưa gắn ({type(exc).__name__})")
            continue
        print(f"{label:<12} -> v{prompt.version}")
    return 0


def _repoint_production(client, name: str, version: int, action: str) -> int:
    """Gắn label production sang nội dung của version đích."""
    source = client.get_prompt(name, version=version, cache_ttl_seconds=0)
    before = client.get_prompt(name, label="production", cache_ttl_seconds=0)
    print(f"trước {action}: production -> v{before.version}")

    created = client.create_prompt(
        name=name,
        type="text",
        prompt=source.prompt,
        labels=["production"],
    )
    print(f"sau  {action}: production -> v{created.version} (nội dung của v{version})")
    return 0


def main() -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Quản lý prompt version/label trên Langfuse")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed", help="Tạo v1 (baseline+production) và v2 (candidate)")
    sub.add_parser("list", help="Xem version đang gắn từng label")
    promote = sub.add_parser("promote", help="Chuyển production sang một version")
    promote.add_argument("version", type=int)
    rollback = sub.add_parser("rollback", help="Trả production về một version cũ")
    rollback.add_argument("version", type=int)
    args = parser.parse_args()

    client = _require_langfuse()
    name = _prompt_name()

    if args.command == "seed":
        return cmd_seed(client, name)
    if args.command == "list":
        return cmd_list(client, name)
    return _repoint_production(client, name, args.version, args.command)


if __name__ == "__main__":
    raise SystemExit(main())
