"""Mint a single-use approval after a local operator confirms the exact comment."""

import argparse
import re
import sys
from pathlib import Path

from dotenv import load_dotenv

from devflow.contracts import SHA, PullRef
from devflow.policy import LocalStore, require_repo


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr_url")
    parser.add_argument("--body-file", required=True, type=Path)
    destination = parser.add_mutually_exclusive_group(required=True)
    destination.add_argument("--head", help="Full SHA for a PR review comment")
    destination.add_argument("--issue", type=int, help="Issue number in the same repository")
    args = parser.parse_args()
    try:
        ref = PullRef.parse(args.pr_url)
        require_repo(ref)
        with args.body_file.open(encoding="utf-8", newline="") as file:
            body = file.read(8001)
        if not body.strip() or len(body) > 8000:
            raise ValueError("The comment must contain 1 to 8000 characters.")
        if args.head is not None:
            if not re.fullmatch(SHA, args.head):
                raise ValueError("A full commit SHA is required.")
            operation = "comment_on_pr"
            target = ref.url + " at " + args.head
            payload = {"target": ref.url, "head": args.head, "body": body}
        else:
            if not 1 <= args.issue <= 9_999_999_999:
                raise ValueError("Enter a positive issue number.")
            operation = "add_comment"
            target = f"https://github.com/{ref.repository}/issues/{args.issue}"
            payload = {"target": ref.url, "number": args.issue, "body": body}
        with (
            open("/dev/tty", encoding="utf-8") as terminal_input,
            open("/dev/tty", "w", encoding="utf-8") as terminal_output,
        ):
            # Escape terminal controls in the preview to prevent fake approval prompts.
            terminal_output.write(f"Destination {target}\nExact comment {body!r}\n")
            terminal_output.write("Type APPROVE to confirm: ")
            terminal_output.flush()
            confirmed = terminal_input.readline().strip() == "APPROVE"
        if not confirmed:
            raise ValueError("Approval was not granted.")
        print(LocalStore().approve(operation, payload))
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
