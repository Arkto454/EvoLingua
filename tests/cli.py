import argparse
import os
import sys

from ..backend.model_provider import make_completer
from ..backend.translator import translate


def main():
    parser = argparse.ArgumentParser(description="EvoLingua 终端试译")
    parser.add_argument("text", help="需要翻译的原文")
    parser.add_argument(
        "--api-type", required=True,
        choices=("openai", "anthropic", "gemini", "ollama"),
    )
    parser.add_argument("--model", required=True)
    parser.add_argument("--target", required=True, help="目标语言")
    parser.add_argument("--base-url")
    parser.add_argument("--context", default="")
    args = parser.parse_args()

    if not all(value.strip() for value in (args.text, args.model, args.target)):
        parser.error("原文、模型名和目标语言不能为空")

    api_key = None
    if args.api_type != "ollama":
        api_key = os.environ.get("EVOLINGUA_API_KEY", "").strip()
        if not api_key:
            parser.error("云服务需要设置 EVOLINGUA_API_KEY")

    try:
        complete = make_completer(
            api_type=args.api_type,
            model=args.model,
            base_url=args.base_url,
            api_key=api_key,
        )
        result = translate(
            args.text, args.target, complete=complete, context=args.context
        )
    except ModuleNotFoundError as error:
        print(f"缺少依赖 {error.name}，请安装后端依赖。", file=sys.stderr)
        return 1
    except Exception as error:
        status = getattr(error, "status_code", None) or getattr(error, "code", None)
        detail = f"HTTP {status}" if isinstance(status, int) else type(error).__name__
        print(f"{args.api_type} 试译失败（{detail}）。", file=sys.stderr)
        return 1

    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())