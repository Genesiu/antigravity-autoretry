# antigravity-autoretry

> Auto-click the **Retry** button when Google Antigravity's agent terminates due to an error. For macOS.

[![Platform](https://img.shields.io/badge/platform-macOS-lightgrey)](#)
[![Python](https://img.shields.io/badge/python-3.9%2B-blue)](#)
[![License](https://img.shields.io/badge/license-MIT-green)](./LICENSE)

Antigravity agent 偶尔会因为网络抖动、rate limit 或其他原因卡在 **Agent terminated due to error** 面板，需要手动点 **Retry** 才能继续。出门、睡觉、开会时这样停在原地很难受。

这个脚本用 macOS 原生 **Accessibility API** 直接读 Antigravity 的 UI 元素树，按名字精确定位 `Retry` 按钮并触发它的点击动作。

- ✅ **不截图、不动鼠标、不抢焦点**
- ✅ 窗口**被遮挡、最小化、在别的 Space、全屏**都能工作
- ✅ 同时守护**多个 Antigravity 项目窗口**
- ✅ 短时间频繁出错会**自适应退避**（最长延至 5 分钟一次），避开服务端高峰
- ✅ 每次 Retry 事件**完整记录**（错误文本 + 时间 + 窗口名）
- ✅ **永不主动退出**，agent 跑多久都等得起

---

## 安装

只依赖一个包（`pyobjc-framework-ApplicationServices`），推荐用虚拟环境：

```bash
git clone https://github.com/Genesiu/antigravity-autoretry.git
cd antigravity-autoretry

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 授权

macOS 的 Accessibility API 需要用户明确授权，**首次运行会失败**并提示缺少权限。

1. 打开：**系统设置 → 隐私与安全性 → 辅助功能（Accessibility）**
2. 把**运行脚本的终端 app**（Terminal.app / iTerm / Warp ...）加到列表并打开开关
3. **重启终端**（一定要重启，否则权限不会生效）

本工具**不需要**屏幕录制权限。

## 使用

```bash
# 守护模式（推荐）：挂着跑，Ctrl+C 停
python3 antigravity_retry.py

# 只观察不点击，检查能不能正确识别
python3 antigravity_retry.py --dry-run

# 跑一次立即退出（适合脚本/cron 调用）
python3 antigravity_retry.py --once

# 调整轮询间隔和空闲退出时间
python3 antigravity_retry.py --interval 3 --max-idle-min 60
```

## 运行效果

```
03:12:15 INFO attaching to Antigravity PID=56055
03:12:15 INFO watching (interval=2.0s) — backoff tiers: ≥0→4s, ≥3→30s, ≥6→120s, ≥11→300s over 60s window
03:14:02 INFO [newfirewall — Review Changes] Retry detected (recent=0/min) — Agent terminated due to error | You can prompt the model to try again or start a new conversation if the error persists. | Dismiss | Copy debug info
03:14:02 INFO [newfirewall — Review Changes] AXPress OK
03:14:34 INFO [newfirewall — Review Changes] Retry detected (recent=1/min) — Agent terminated due to error | ...
03:14:34 INFO [newfirewall — Review Changes] AXPress OK
...
```

事件日志同步落盘到 `logs/retries.log`，可以 `tail -f logs/retries.log` 观察。

## 自适应退避

60 秒滑动窗口内统计每个窗口独立的点击次数，决定下一次的最小冷却：

| 最近 60s 内点过 | 下次最少等 |
|:---:|:---:|
| 0–2 次 | 4s |
| 3–5 次 | 30s |
| 6–10 次 | 2 分钟 |
| ≥ 11 次 | 5 分钟 |

平静下来会自动降级回 4s。规则在 `antigravity_retry.py` 开头的 `BACKOFF_TIERS` 可改。

## 排障

如果脚本没反应、或者你怀疑 AX 树没暴露：

```bash
# 列出所有包含 "retry" 字样的元素
python3 ax_probe.py --retry

# 列出所有按钮（信息多）
python3 ax_probe.py --all-buttons

# 直接触发一次 Retry 点击
python3 ax_probe.py --press
```

常见问题：

- **"Accessibility permission missing"** → 没重启终端。关掉整个 Terminal/iTerm 重新打开。
- **找不到 Antigravity 进程** → 脚本靠 `pgrep` 查 `/Applications/Antigravity.app/Contents/MacOS/Electron`，如果 Antigravity 装在非默认路径，改一下 `APP_NAME` 附近的逻辑。
- **AX 树里没有 Retry 按钮** → Chromium 懒加载 AX 树，通常脚本会自动 poke；如果你在 `ax_probe.py --retry` 里就看不到，尝试先在 Antigravity 里点一下别的按钮，再重跑。

## 工作原理

1. `pgrep` 找到 Antigravity 的 Electron 主进程 PID
2. `AXUIElementCreateApplication(pid)` 拿到 AX 根元素
3. 通过 `AXManualAccessibility` / `AXEnhancedUserInterface` 唤醒 Chromium 的 AX 树
4. 遍历所有 `AXWindows`，递归查找 `AXRole=AXButton, AXTitle=="Retry"`
5. 找到 → 从 Retry 按钮向上 4 层取对话框容器，收集所有文本作为错误详情记录
6. `AXUIElementPerformAction(el, "AXPress")` 触发点击——等价于用户鼠标点击，但不经过屏幕坐标

## 贡献

Bug / PR 欢迎。主要感兴趣的方向：

- 检测其他需要自动处理的确认对话框（比如 `Allow / Deny`）
- Windows / Linux 版（对应平台的 AX 机制）

本项目面向会用命令行、愿意自己排障的开发者，不提供图形化安装。

## License

[MIT](./LICENSE)
