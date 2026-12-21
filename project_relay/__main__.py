"""Run the local Project Relay admin desk."""

import argparse
from pathlib import Path

from .http import serve


def main():
    parser = argparse.ArgumentParser(description='Project Relay 本地管理后台')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--db', default='data/pm.sqlite3')
    args = parser.parse_args()
    if args.host != '127.0.0.1':
        raise SystemExit('只监听 127.0.0.1')
    path = Path(args.db)
    path.parent.mkdir(parents=True, exist_ok=True)
    server = serve(path, args.port)
    print(f'Project Relay 预览 http://127.0.0.1:{args.port}/  数据 {path}  不外发', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.service.close()
        server.server_close()


if __name__ == '__main__':
    main()
