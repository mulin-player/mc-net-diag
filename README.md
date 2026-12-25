# 联机诊断（mc-net-diag）

[![test](https://github.com/mulin-player/mc-net-diag/actions/workflows/test.yml/badge.svg)](https://github.com/mulin-player/mc-net-diag/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

GitHub：https://github.com/mulin-player/mc-net-diag

> Minecraft 异地联机掉线时，判断问题在主机、朋友，还是中转节点。

用内网穿透和朋友玩 Minecraft 时，掉线很常见，但很难说清是“主机的问题”、
“朋友的问题”，还是“中转节点的问题”。这个工具在主机和朋友两边各自测量，
再把两份报告合并到同一条时间轴，给出有证据、有置信度的归因和建议。

它只做本地测量和规则推断，不会修改你的系统、防火墙、路由器或游戏设置。

## 界面

![开始诊断](docs/screenshots/01-start.png)

![实时监测](docs/screenshots/02-live.png)

![对比报告](docs/screenshots/03-report.png)

![建议清单](docs/screenshots/04-advice.png)

> 截图使用示例数据；界面以最新版本为准。

## 它适合

- 用 frp / Sakura FRP 等内网穿透工具，和朋友异地联机 Minecraft 的 Windows 玩家；
- 想知道“掉线到底发生在主机、朋友还是中转节点”的人；
- 想要证据而不是互相猜的人。

## 它不做什么

- 不是穿透工具、加速器、外挂或联机大厅；
- 不会自动修复网络，也不会修改系统设置；
- 不是 Mojang / Microsoft / Sakura FRP 的官方项目。

## 能判断什么

路径是 **主机 → 中转节点 → 朋友**。工具把两端测量合并后，会区分：

- 主机本地网络 / 朋友本地网络
- 主机 → 中转节点 / 朋友 → 中转节点
- 中转节点
- 主机服务端卡顿
- 主机上传带宽

每个结论都附带判定依据、置信度和未排除的可能。

## 快速开始

### 下载 exe（给朋友最省事）

1. 从 [GitHub Releases](https://github.com/mulin-player/mc-net-diag/releases) 下载最新的单文件 `mc-net-diag-v0.2.0.exe`，或下载便携 ZIP 后解压出 `联机诊断.exe`。
2. 双击运行，浏览器会自动打开界面（只监听本机 127.0.0.1）。
3. 关掉浏览器标签页不会退出服务；关闭命令行窗口，或点界面右上角的 **×**，退出本地服务。

> GitHub Release 的单文件资源使用 ASCII 文件名 `mc-net-diag-v0.2.0.exe`，便携 ZIP 内保留 `联机诊断.exe`；它们是同一个程序。

如果提示临时目录不可写，发布包里同时提供的 `run-exe.bat` + `MCNetDiag.exe` 是备用启动方式。它们和 `联机诊断.exe` 是同一个程序。

### 用源码运行

- 双击 `start.bat`；
- 或在目录里执行 `python app.py`。

需要 Python 3.11+（只用了标准库，没有第三方依赖）。

## 怎么用

1. **确认角色**：开服的一方选「我是主机」，进服的一方选「我是朋友」。两边都运行同一份程序。
2. **主机生成测试码**：点「生成测试码」，把测试码发给朋友。
3. **朋友粘贴测试码**：朋友粘贴后点「应用」，再点「开始测量」。两边尽量同时开始。
4. **中途掉线时点「标记掉线时刻」**。程序也会读取服务端 `latest.log` 里的 `Timed out` / `lost connection` / `Can't keep up`。
5. **导出报告并合并**：一方结束后点「导出报告」，把 JSON 发给对方；对方点「导入对方报告」。同一个会话 ID 的两份报告才会合并。
6. **看结论和建议**：报告页给出时间轴、证据、置信度和未排除项；建议页给出可执行步骤和「给朋友的清单」。

## 自动识别

启动时会自动尝试读取：

- 本机内网 IP、默认网关、网关 DNS、网卡名称
- 公网 IP
- `frpc.toml` / `frpc.ini`（扫描当前目录、程序目录和常见目录）
- **Sakura FRP 桌面启动器的服务日志**：`%ProgramData%\SakuraFrpService\Logs\SakuraFrpService.YYYYMMDD.log`
- 服务端 `server.properties` 里的端口、online-mode、whitelist
- 服务端 `logs/latest.log`，或客户端 `%APPDATA%\.minecraft\logs\latest.log`
- 与公网时间源对齐的时钟偏移

这些都可以在「手动修正」里改：节点地址、远程端口、本地端口、公网参照、测试时长、上行带宽、日志路径。

### 从 Sakura FRP 日志读节点地址和端口

Sakura 的 frpc 是启动器用 `--stdin_config` 拉起来的，没有 `frpc.toml` 可读，所以要看它的服务日志。日志里通常有（下面的地址是示例，不是固定值）：

```text
隧道本地端口为 25565, 正在自动监测 Minecraft 局域网游戏
正在连接节点 [node.example.com, tcp]
使用 >>frp.example.com:12345<< 连接你的隧道
- 移动: node.example.com:12345
```

- 给朋友连接用的入口：`frp.example.com`，远程端口 `12345`（日志里通常还会给出 `dx` / `yd` / `lt` 等运营商线路）。
- 主机 frpc 实际连到的节点：`node.example.com`（程序会显示在“穿透链路”下面）。
- 本地端口：`25565`。
- 程序会自动取最后一条“使用 >>…:端口<<”和它前面最近的本地端口 / 节点。

如果程序没有识别到，点“重新识别”时按钮和状态会变成“识别中…”，完成后会弹出一条明确的“识别完成：已找到隧道 … / 未找到穿透配置”的提示。日志里没有 `frpc.toml` 时也建议手动核对一次，尤其是多隧道同时开启的情况。

## 数据与隐私

- 所有数据只在本机。测试页面只监听 `127.0.0.1`，不向公网开放端口，不上传报告。
- 测试码只是节点地址、端口、时长和会话 ID 的 base64 编码，不含账号或令牌。
- 报告只包含测量结果、事件和服务端状态；**不包含服务端日志全文**，不包含你的日志路径。
- 报告会包含网关地址、节点地址/端口和可能的玩家名；分享前请先确认，必要时打码。
- 服务端 `latest.log` 只在本机读取，用来提取关键字事件。
- 源码运行时数据在 `data/reports/`；打包版在 exe 同级的 `mc-net-diag-data\data\reports\`（如果 exe 所在目录不可写，会自动回退到 `%LOCALAPPDATA%\mc-net-diag\data\reports\`）。

## 测量说明与限制

- Ping 使用 Windows 原生 ICMP（不需要管理员权限）；每 1 秒一个样本。ICMP 被运营商 / 路由器禁用时会显示丢包，这是测量源本身的问题，不是工具能修的。
- 公网参照默认 `223.5.5.5`，只作为参考线；最终判定主要看**两端到网关、到中转节点**的对比，以及主机上传和服务端日志。
- 上传速率来自系统级 `netstat -e`，不是只统计 Minecraft。填写「宽带上行」后会计算占用比例；不填就只显示峰值。
- 服务端 TPS 不直接读取。工具读取 `Can't keep up!` 和 `Timed out` 日志关键字，再结合网络丢包判断「服务端卡顿」还是「网络问题」。
- 判定是规则推断，不是法院判决。报告会把「未排除」的可能一起列出来，并建议复测确认。
- 两端最好同时开始，时间窗至少重叠 10 秒；时间不同步或重叠太短会显示「证据不足」。
- 目前面向 Windows 10/11（IPv4 ICMP + `netstat` + PowerShell 系统识别）。

## 退出 / 重启

- 关闭命令行窗口，或点界面右上角 ×。
- 重新双击 exe / `start.bat` 即可。
- 历史报告保留在数据目录里。

## 安全建议

工具本身不修改系统、防火墙、路由器或游戏设置。它会给建议，不会自动改：

- 正版开服请保持 `online-mode=true` + 白名单；
- 不要把穿透入口公网裸奔，不要把 token 发给别人；
- 不要为了「修网络」关闭防火墙或杀毒软件。

## 测试

```text
python -m unittest discover -s tests -v
```

覆盖：朋友到节点、朋友本地、主机本地、主机到节点、节点、主机服务端、上传带宽、无证据、等待对方、时间窗不重叠、建议生成、测试码往返。

CI 会在 Windows runner 上运行同一套命令，见 [`.github/workflows/test.yml`](.github/workflows/test.yml)。

## 目录

```text
app.py                  启动入口
netdiag/system_info.py  自动识别 / 公网 IP / NTP / frpc / server.properties
netdiag/measure.py      ICMP / TCP 探测
netdiag/logwatch.py     增量日志读取
netdiag/session.py      采集会话与报告
netdiag/analysis.py     合并、判定、建议
netdiag/state.py        应用状态、会话、报告导入导出
netdiag/server.py       本地 HTTP 服务与静态文件
netdiag/static/         界面（HTML / CSS / JS）
tests/                  判定规则测试
docs/screenshots/       示例截图（示例数据）
.github/workflows/      GitHub Actions 测试
start.bat               源码启动脚本
run-exe.bat             发布包备用启动脚本（需配 MCNetDiag.exe）
data/                   源码运行时的报告与临时文件（不提交）
```

## 打包

```powershell
python -m pip install -r requirements-dev.txt
pyinstaller --noconfirm --clean --onefile --console --name "联机诊断" --add-data "netdiag\static;netdiag\static" app.py
```

打包版优先把数据放在 exe 同级的 `mc-net-diag-data`，不可写时回退到 `%LOCALAPPDATA%\mc-net-diag`，不会写到临时解包目录。

如果发布包里要同时带上 `run-exe.bat` 备用启动方式，把 `dist\联机诊断.exe` 另存一份为 `dist\MCNetDiag.exe` 即可。

## 贡献 / 安全

- 欢迎提交 issue 和 PR；开发约定见 [CONTRIBUTING.md](CONTRIBUTING.md)。
- 报告、测试码和日志可能包含局域网网关、节点地址、玩家名；不要在公开 issue 里贴真实数据。安全说明见 [SECURITY.md](SECURITY.md)。

## License

[MIT License](LICENSE)

## 作者 / 免责声明

作者：Qi_Ran（柒染-MC，抖音 Qi_Ran150）

Minecraft 是 Mojang Synergies AB 的商标。本项目与 Mojang / Microsoft 无关，也与 Sakura FRP 官方无关。
