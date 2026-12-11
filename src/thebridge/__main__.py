from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="thebridge")
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="启动 API 和已构建的 Web UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)

    validate = commands.add_parser("validate", help="校验任务 DSL")
    validate.add_argument("path", type=Path)

    run = commands.add_parser("run", help="通过 ADB 和视觉插件执行任务 DSL")
    run.add_argument("path", type=Path)
    run.add_argument("--serial")
    run.add_argument("--restart-app", metavar="PACKAGE", help="显式重启指定 Android 应用后执行任务")
    run.add_argument("--config", type=Path, help="插件 ID 到配置的 JSON 文件")
    run.add_argument("--params", type=Path, help="覆盖任务参数的 JSON 文件")
    run.add_argument("--timeout", type=float, default=180)
    run.add_argument("--trace-dir", type=Path, help="保存原始截图与事件日志")
    run.add_argument("--plugins", nargs="+", default=None, help="启用的插件 ID 列表")

    commands.add_parser("check", help="运行离线自检")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    if args.command == "serve":
        import uvicorn

        uvicorn.run("thebridge.app:app", host=args.host, port=args.port, reload=False)
    elif args.command == "validate":
        from thebridge_core.dsl import load_task

        task = load_task(args.path)
        print(f"valid task: {task.id} ({len(task.states)} states)")
    elif args.command == "run":
        from thebridge.execution import DEFAULT_PLUGINS, run_task

        try:
            result = asyncio.run(
                run_task(
                    args.path,
                    serial=args.serial,
                    config_path=args.config,
                    params_path=args.params,
                    timeout_seconds=args.timeout,
                    trace_dir=args.trace_dir,
                    plugins=args.plugins or DEFAULT_PLUGINS,
                    restart_app=args.restart_app,
                )
            )
        except Exception as exc:
            print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False))
            raise SystemExit(1) from None
        print(json.dumps({"status": "finished", **asdict(result)}, ensure_ascii=False))
    else:
        from thebridge.checks import run_checks

        asyncio.run(run_checks())


if __name__ == "__main__":
    main()
