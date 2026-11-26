"""本地启动入口：python3 -m openday.main data/source_records.json [--port 8000]"""

import argparse

from .api import serve


def main():
    parser = argparse.ArgumentParser(description="联合开放日预约与交接接口服务")
    parser.add_argument("data", help="交换记录 JSON 路径")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--ingest", action="store_true",
        help="启动时回放资料中的 observations（含晚报记录）",
    )
    args = parser.parse_args()
    httpd = serve(args.data, args.host, args.port, ingest=args.ingest)
    print(f"开放日接口服务运行于 http://{args.host}:{args.port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.shutdown()


if __name__ == "__main__":
    main()
