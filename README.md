# CodexQuotaBar

CodexQuotaBar is a small macOS menu bar app for showing local Codex quota at a glance.

## 开发与版本管理

- 日常开发统一使用 `main`，一个完整的小改动做一次提交，验证后及时推送。
- 仅在大幅实验时临时开分支；确认采用后合回 `main`。
- 已发布版本用 `vX.Y.Z` 标签定位；本机候选用带构建号的标签定位，不等于已发布安装包。
- 当前主线沿用已认可的石墨双环设计；`v0.4.2-build7` 保存精修前的源码回退点。该标签不是正式 Release。
- 旧的胶囊、驾驶舱、7d 和 polish 分支保留作历史参考，不再作为日常开发入口；不自动删除。

## Goal

Show Codex 5-hour and 7-day quota directly in the macOS status bar with a compact visual style:

```text
5h  ooo--  52%
7d  oo---  42%
```

The app is lightweight, local-first, and easy to inspect.

See [REQUIREMENTS.md](REQUIREMENTS.md) for the current product requirements and safety boundaries.

See [CHANGELOG.md](CHANGELOG.md) for release notes.

## Actual Preview

Menu bar display:

![CodexQuotaBar menu bar preview](docs/assets/status-bar-preview.png)

Dropdown menu:

![CodexQuotaBar dropdown menu preview](docs/assets/menu-preview.png)

Floating ball:

<table>
  <tr>
    <td align="center"><img src="docs/assets/floating-ball-preview.png" alt="CodexQuotaBar floating ball healthy state" width="54"></td>
    <td align="center"><img src="docs/assets/floating-ball-warning-preview.png" alt="CodexQuotaBar floating ball warning state" width="54"></td>
  </tr>
  <tr>
    <td align="center">Healthy</td>
    <td align="center">Mixed</td>
  </tr>
</table>

## Current Scope

- Show 5-hour quota percentage in the menu bar.
- Show 7-day quota percentage in the menu bar.
- Use five small signal dots/bars for each quota row.
- Color status by remaining quota:
  - Green: greater than 60%
  - Orange: 20% to 60%
  - Red: less than 20%
- Refresh quota every 60 seconds in the background and every 15 seconds while the menu or floating details are visible. Manual refresh bypasses the normal wait and merges with any in-flight request. Failures back off automatically.
- Use a 260px main menu with quota-colored percentage text; period and reset labels remain neutral.
- Show a small floating ball by default.
- Remember floating ball visibility and position.
- Record local quota history for trend estimates.
- Summarize local Codex Token counts for today, 7 days, 30 days, this month, or all records.
- Provide a menu with:
  - Direct 5-hour and 7-day quota rows with reset date/time
  - Manual refresh
  - `Usage statistics` submenu for period, Token totals, input/cache/output composition, trends, and projection
  - `Settings` submenu for the optional floating ball, `Open Codex`, Open at Login, and Clear Local Data
  - Quit

## Install From GitHub Releases

Download the latest `CodexQuotaBar-*.app.zip` or available `.dmg` from [GitHub Releases](https://github.com/DavidTang0515/CodexQuotaBar/releases/latest).

1. Extract the ZIP, or open the DMG.
2. Drag `CodexQuotaBar.app` into `Applications`.
3. Open `CodexQuotaBar` from Applications.
4. If macOS blocks the app, open System Settings > Privacy & Security and allow it.

Requirements:

- Apple Silicon (arm64), macOS 13 or newer.
- ChatGPT desktop app, legacy Codex desktop app, or Codex CLI installed.
- Reading quota requires a ChatGPT account authenticated in the local Codex app-server. API-only or unauthenticated setups may show `--` (unknown quota).

Uninstall:

1. Quit CodexQuotaBar from the menu bar.
2. Move `/Applications/CodexQuotaBar.app` to Trash.
3. Optional clean removal: use `Clear Local Data...` from the app menu before quitting,
   or move `~/Library/Application Support/CodexQuotaBar` to Trash after quitting.

The release is ad-hoc signed and not notarized. It does not install a LaunchAgent, daemon, or auto-updater. Open at Login is optional and controlled from the app menu.

## Versioning

- `v0.1.0` is the first public test release.
- `v0.2.0` adds the floating ball, saved UI preferences, startup retry, and Open at Login.
- `v0.2.1` restores quota access after the Codex desktop app moved into ChatGPT.
- `v0.3.0` adds local quota history, usage trend estimates, and local data cleanup.
- `v0.4.0` adds local Token summaries and refresh hardening while retaining the 5-hour and 7-day display.
- `v0.4.1` refines the compact dual-ring floating ball, two-line quota details, and grouped menu layout without changing the local data boundary.

## Safety Boundaries

- Do not read browser cookies.
- Do not read `~/.codex/auth.json`.
- Only extract Token-count, timestamp, and model metadata from `~/.codex/sessions` and `~/.codex/archived_sessions`; do not scan unrelated project folders.
- Do not store prompts or responses.
- The Codex CLI may maintain its own runtime state under `~/.codex`.
- Store UI preferences, quota history, and the local Token index in `~/Library/Application Support/CodexQuotaBar`.
- Quota history is stored in `history.sqlite` and contains only timestamps, remaining quota percentages, reset times, plan, and source.
- Keep quota history local and prune it to the recent retention window.
- Do not install a LaunchAgent.
- Do not add auto-update.
- Do not use batch-delete commands such as `rm -rf`.

## Run Locally

Build the local app bundle:

```bash
./script/build.sh
```

Run the menu bar app:

```bash
./script/run.sh
```

The app bundle is created at:

```text
native/build/CodexQuotaBar.app
```

This local build is not installed into `/Applications` and does not add a LaunchAgent, daemon, or auto-updater.

`native/version.json` is the shared version/build source for the bundle, helper and release package. `run.sh` rebuilds before opening; an already running instance is activated, so quit it first to try a different candidate.

## Development Checks

### 0.4.5 修复说明

- 修复日志文件被等内容替换后无法继续采集：验证原有Token前缀后恢复游标。
- 修复残留睡眠状态影响后续刷新：用户操作、屏幕唤醒和会话激活均可恢复调度。
- 额度与Token独立恢复，避免额度新鲜时Token仍长时间不更新。

- 修复超大消息记录阻断后续 Token 更新，新增完整行增量读取与重复扫描去重。
- 不完整统计不会把未知用量显示为零；历史日志缺失时仍会明确提示“部分记录”。
- 额度趋势容忍重置时间秒级抖动，数据过期、观测不足或断档时限制预测。
- Token 后台每5分钟、用量菜单可见时每60秒更新；额度与 Token 分开调度。

实现与验证说明见 [统计可靠性修复](docs/statistics-reliability.md)。当前源码版本为0.4.5/build11；安装包见 [Releases](https://github.com/DavidTang0515/CodexQuotaBar/releases)。

Run Python regression tests and the synthetic usage benchmark:

```bash
python3 script/test.py
python3 script/benchmark_usage.py
```

Test fixtures are retained in the temporary directory for inspection. Native harnesses must include `HelperRunner.swift` when compiled:

```bash
mkdir -p native/build-checks/module-cache
swiftc native/HelperRunner.swift native/helper_runner_harness.swift \
  -parse-as-library -module-cache-path native/build-checks/module-cache \
  -o native/build-checks/helper-harness -framework Foundation
native/build-checks/helper-harness
swiftc native/HelperRunner.swift native/CodexQuotaBar.swift native/refresh_behavior_harness.swift \
  -D UI_TESTING -parse-as-library -target arm64-apple-macosx13.0 \
  -module-cache-path native/build-checks/module-cache \
  -o native/build-checks/refresh-harness \
  -framework AppKit -framework Foundation -framework ServiceManagement -framework Network -lsqlite3
CODEX_QUOTA_BAR_SUPPORT_DIR="$(mktemp -d /private/tmp/cqb-integration.XXXXXX)" native/build-checks/refresh-harness --integration
CODEX_QUOTA_BAR_SUPPORT_DIR="$(mktemp -d /private/tmp/cqb-tracking.XXXXXX)" native/build-checks/refresh-harness --tracking
```

AppKit checks require a graphical login session and an explicit `PASS` result. For isolated 600-second scheduler measurements, run the refresh harness with `--soak` or `--soak --visible` and a distinct `CODEX_QUOTA_BAR_SUPPORT_DIR`. These use fake readers and do not measure end-to-end helper energy consumption.

## Packaging

Package a release build:

```bash
./script/package_release.sh
```

Release artifacts are written to:

```text
release/
```

## Proposed Tech Stack

- Swift + AppKit for the macOS status bar app.
- Python helpers for reading local Codex quota and aggregating local Token metadata.
- Shell scripts only for simple build commands.

## Reference Style

The target visual direction is a compact blue status bar block:

```text
5h  [5 quota bars]  52%
7d  [5 quota bars]  42%
```

Keep the display simple and readable. Do not add a right-side Codex icon; the reference image included the native Codex icon by accident. Each row should keep 5 equal-height bars, with each bar representing about 20%. Keep the bars close to the percentage text so the quota relationship is easy to read.

Avoid adding hardware metrics, themes, update systems, logs, or background persistence until the basic quota display is stable.
