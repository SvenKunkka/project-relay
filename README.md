# Project Relay

Local project desk. It shows a synthetic sample, previews follow-ups, and writes an on-disk archive. It does not connect to a live chat or spreadsheet service.

本地项目管理后台。它展示一套合成样例，预览跟进，并把确认写进本机档案。它不连接真实的聊天或表格服务。

License: LicenseRef-MITNC-1.0. See `LICENSE`. Copyright (c) 2026 SvenKunkka.

## Clock / 时钟

The command `python -m project_relay` schedules with the current time in Asia/Shanghai.

Tests and the default `Service()` inject 2026-12-21 09:00 Asia/Shanghai. Injected results do not follow the wall clock.

命令行 `python -m project_relay` 用 Asia/Shanghai 的当前时间调度。

测试和默认的 `Service()` 注入 2026-12-21 09:00（Asia/Shanghai）。注入之后，结果不随墙上时间变化。

## Boundary / 边界

This program only previews on this computer and stores a local archive.

- It listens on `127.0.0.1` only.
- It does not log in to Feishu or Lark.
- It does not expose or call an event subscription URL.
- It does not sync a live spreadsheet.
- It does not send messages.
- It does not read group history.
- Outbound delivery stays off. Confirming a preview updates the local archive only.
- The background scheduler creates local previews and does not send.
- Adapter modules record the shape of a Feishu Open API request. They do not open a socket. Those URL strings are not a bundled SDK.

本程序只做本机预览和本地档案。

- 只监听 `127.0.0.1`。
- 不登录飞书。
- 不提供、也不调用事件订阅网址。
- 不同步线上表格。
- 不发送消息。
- 不读取群历史。
- 外发保持关闭。确认预览只更新本地档案。
- 后台调度只生成本地预览，不发送。
- 适配器只记录飞书开放接口的请求形状，不打开网络连接。这些网址不是随附的 SDK。

## Install / 安装

Requires Python 3.9 or newer and the standard library. There are no third-party runtime dependencies, and this repository does not vendor third-party code. Your own Python installation is not redistributed.

需要 Python 3.9 或更高版本和标准库。没有第三方运行时依赖，本仓库也不附带第三方代码。

Run these commands from this directory:

在本目录执行：

```sh
PYTHONPATH=. python3 -m project_relay --port 8765
```

If that port is already in use, pass another port. Open `http://127.0.0.1:8765/`. The database file is `data/pm.sqlite3`, created on first start. Delete that file and start again to restore the synthetic sample. Stop the process with Ctrl+C.

端口被占用时换一个端口。浏览器打开 `http://127.0.0.1:8765/`。数据文件是首次启动时创建的 `data/pm.sqlite3`。删掉该文件再启动，会回到合成样例。用 Ctrl+C 停止。

## Synthetic sample / 合成样例

The sample projects are Cedar, Grove, Fern, and Cafe. The sample people are 示例甲, 示例乙, 示例丙, 示例丁, 示例戊, and 示例联系人. Factories are 示例甲厂, 示例乙厂, and 示例活动组. `examples/sheet.json` is the same kind of fictional sheet. None of these names is a company plan or a staff directory.

样例项目是 Cedar、Grove、Fern 和 Cafe。样例人物是示例甲、示例乙、示例丙、示例丁、示例戊和示例联系人。工厂是示例甲厂、示例乙厂和示例活动组。`examples/sheet.json` 是同一类虚构表格。这些名字不是公司计划，也不是员工名册。

## Test / 测试

```sh
PYTHONPATH=. python3 -B -m unittest discover -s tests
```

The tests build temporary databases and inject the fixed clock. They do not read `data/pm.sqlite3`.

测试会自建临时数据库，并注入固定时钟。测试不读取 `data/pm.sqlite3`。

## Third-party material / 第三方材料

Project license: LicenseRef-MITNC-1.0.

No third-party package, font, image, or SDK is included. Python itself stays under the license of the interpreter you already have.

本项目许可是 LicenseRef-MITNC-1.0。

没有附带第三方包、字体、图片或 SDK。Python 解释器仍使用你本机已有的许可。

## Publication / 发布

Repository [SvenKunkka/project-relay](https://github.com/SvenKunkka/project-relay). Run the renamed module with `python3 -m project_relay` from the same working directory to reuse `data/pm.sqlite3`. Outbound delivery stays off.

仓库为 [SvenKunkka/project-relay](https://github.com/SvenKunkka/project-relay)。在原工作目录执行 `python3 -m project_relay` 可继续使用原有的 `data/pm.sqlite3`。外发保持关闭。
