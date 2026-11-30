# AGY2-FundAdvisory v2.7.2 设计方案：端到端安全加固 × Android 深度原生能力（方案 A）× 私行级专业排版与 UX 重构

- **目标版本**：`v2.7.2`（严格沿用 `2.7.x` 迭代序列，绝不修改既有 `v2.7.1`）
- **配套独立产出**：新建独立原生仓库开发指导书 [docs/ANDROID_NATIVE_COMPOSE_DEV_GUIDE.md](../../ANDROID_NATIVE_COMPOSE_DEV_GUIDE.md)（面向未来 Jetpack Compose 独立仓库，含与主仓库能力同步机制）

---

## 一、Android & Windows 安全、签名与无缝升级加固（兼顾安全 / 性能 / 兼容性）

### 1. Android 侧加固方案
| 隐患 | 修复方案 | 性能与兼容性考量 |
|---|---|---|
| 本机 `keystore_info.txt` 明文裸放 | 清理本地明文密码文件（提示用户转存密码管理器或加密归档），仅由 GitHub Secrets 持有签名口令 | 零运行时开销 |
| CI 命令行暴露密码 + Tag 发布 fail-open | `release-android.yml` 改用 `--ks-pass env:ANDROID_KEYSTORE_PASSWORD`、`--key-pass env:ANDROID_KEY_PASSWORD`；增加 `trap 'rm -f "$KS_PATH"' EXIT`；Tag 发布缺失 Secret 时直接阻断失败（fail-closed）；新增公钥 SHA-256 指纹固定校验与 `versionCode` 校验 | 零构建耗时增加；彻底杜绝误发“破坏覆盖升级”的坏包 |
| `AndroidManifest.xml` 允许备份/明文流量 | `patch_android_edge_to_edge.py` 强制写入 `android:allowBackup="false"` 与 `android:usesCleartextTraffic="false"` | 全量网络请求均已走 HTTPS，零兼容破坏，保护本地账本不被 ADB/云备份窃取 |
| WebView `"csp": null` | `mobile/src-tauri/tauri.conf.json` 配置严格同源 CSP（允许 `'self'`、`ipc:`、`http(s)://ipc.localhost`、`data:/blob:`、`unsafe-inline` 兼容 Tailwind/ECharts） | ECharts Canvas/SVG 零报错，零性能损耗 |

### 2. Windows 侧加固方案
| 隐患 | 修复方案 | 性能与兼容性考量 |
|---|---|---|
| 本地 API 零鉴权（CSRF / DNS-Rebinding / 本机越权） | ① `sidecar.rs` 每次启动生成 32 字节随机 `AGY2_AUTH_TOKEN` 经环境变量传入 `agy2-engine.exe`（不走命令行参数）；② `api_server.py` 启用 `Host` 白名单防 DNS-Rebinding，当 `AGY2_AUTH_TOKEN` 存在时对 `/api/v1/*`（除 `/api/v1/health`）强制校验 `X-AGY2-Token`（`hmac.compare_digest`）；③ `GET /` 返回 `index.html` 时仅在内存注入 `<meta name="agy2-session-token">`，前端 `client.ts` 自动读取并附带请求头 | 校验耗时 `<0.01ms`；纯 Web 开发/pytest 不设环境变量时保持 100% 向后兼容；Desktop 冻结版 100% 免疫本机越权 |
| 托盘 `CloseRequested` 拦截导致 NSIS 升级文件锁 | 新增 `desktop/src-tauri/nsis/hooks.nsh`（`NSIS_HOOK_PREINSTALL`）在写入文件前温和并兜底结束托盘中的旧 `AGY2-FundAdvisory.exe` 与 `agy2-engine.exe`，配合 Win32 `KILL_ON_JOB_CLOSE` Job Object，同时完整保留 `%APPDATA%\AGY2-FundAdvisory\` 用户账本 | 覆盖升级零“文件被占用”报错，零数据丢失 |
| 桌面端 `"csp": null` + 缺校验文件 | 启用收紧版桌面 CSP（仅允许 `'self'` 与 `http://127.0.0.1:*`）；`release-desktop-windows.yml` 自动生成并上传 `SHA256SUMS-windows.txt` | 零兼容破坏，方便用户校验安装包完整性 |

---

## 二、Android 方案 A 深度原生能力补齐（最小必要 + 零中国大陆不可用依赖）

通过 `MainActivity.kt` 注册受控 `@JavascriptInterface`（`window.AGY2Native`）并在前端封装 `web/src/utils/androidNative.ts`（桌面/Web 端自动安全降级），在「数据与账本 → 客户端与隐私」面板提供统一开关：

1. **隐私防偷窥开关（`FLAG_SECURE`）— 严格默认关闭（`false`）**：
   - 开启后立即生效并持久化至 `SharedPreferences`，切后台自动遮蔽多任务预览缩略图并阻止系统截屏/录屏；默认关闭确保用户平时可自由截图分享。
2. **生物识别/设备锁屏解锁（默认关闭，用户按需开启）**：
   - 调用系统原生 `KeyguardManager` / `BiometricPrompt`（Android 9+ 原生系统 API，不额外引入笨重依赖），开启后每次冷启动或后台切回超 3 分钟需指纹/面容/设备 PIN 解锁后才展示持仓金额。
3. **系统原生分享 & 真实文件导出（SAF）**：
   - 调仓执行清单新增「系统分享」调用 `Intent.ACTION_SEND`（直达微信/备忘录/钉钉）；
   - 账本 JSON 备份导出调用 Android SAF（`ACTION_CREATE_DOCUMENT`），真正写入用户指定目录或「下载」目录，彻底解决 WebView 下载无响应问题。
4. **14:25 交易日尾盘本地原生提醒（默认关闭，用户一键开启）**：
   - 使用省电型系统 `AlarmManager` + `BroadcastReceiver` + `NotificationChannel`（无后台常驻进程、零耗电；Android 13+ 按需申请 `POST_NOTIFICATIONS`），工作日 14:25 自动弹出本地通知，点击直达「市场信号 / 调仓执行」。
5. **原生触感反馈（`HapticFeedback`）**：
   - 底部 Tab 切换、调仓打卡勾选、方案求解完成触发细腻的原生 `KEYBOARD_TAP` / `CONFIRM` 震动反馈。
6. **关于 Android 离线截图 OCR 的审慎取舍**：
   - Google ML Kit 中文识别包在无代理的中国大陆环境下存在模型拉取失败风险，且内置模型会使每个 ABI APK 暴增 +25MB；本版在方案 A 中继续主推「文本粘贴导入 + 手工录入」，并将离线端侧 OCR（PaddleOCR Lite / ONNX Runtime Android）完整规划写入独立原生仓库开发文档。

---

## 三、私行级专业 UI/UX 与排版重构规范

彻底收回 `v2.7.1` 中过于口语化的问句（如“工厂忙不忙”“便宜吗”“钱是怎么赚的”“准不准”），建立**「专业主标题 + 精炼业务副标题 + 定性状态徽标 + ? 专业公式弹窗」**四层排版体系：

1. **三端统一 4 大主导航命名（桌面顶栏与手机底栏 100% 一致）**：
   - **`量化方案`**（原 量化实验室 / 量化方案）
   - **`市场信号`**（原 市场与信号 / 市场速决）
   - **`持仓风控`**（原 实盘与风控 / 持仓止盈）
   - **`调仓执行`**（原 调仓执行 / 调仓清单）
2. **专业克制的术语对照表（消除口水话，同时拒绝裸英文缩写堆砌）**：
   - 「钱是怎么赚的？」 → **「收益归因拆解」** + 副标题：`拆解市场行情、选基超额与择时操作三项贡献`（列标：`市场行情 (Beta)` / `选基超额 (Alpha)` / `择时与纪律` / `组合总收益`）
   - 「盘中估值准不准？」 → **「盘中估值偏差监测」** + 副标题：`近 60 日自动比对盘中估算与盘后官方净值`（列标：`平均误差 (MAE)` / `动态校准标的` / `显著偏离预警`）
   - 「宏观经济温度计 & 持仓排雷检查」 → **「宏观景气与持仓排雷」**（维度名：**`股债性价比 (ERP)`**、**`货币活化度 (M1-M2)`**、**`制造业景气 (PMI)`**、**`外汇储备与中美利差`**，右侧徽标：`景气评分 61.9 · 估值占优`）
   - 「系统策略真账本」 → **「模型组合实盘追踪」** + 副标题：`C1~C5 样本外逐日官方净值记账 · 实扣申赎费率`
   - 「历史大跌抗压测试（如果重演股灾会亏多少）」 → **「极端情景压力测试」** + 副标题：`基于历史危机区间测算组合潜在最大回撤`
   - 「调仓对比（调仓前躺平 vs 调仓后实盘）」 → **「调仓前后基准对照」** + 副标题：`冻结调仓前持仓快照，持续检验调仓真实超额`
   - 「性价比评分 / 盲测胜率」 → **「夏普比率 / 样本外胜率」**（旁注克制定性徽标，如 `风险收益优` / `历史防御佳`，避免裸数字令用户困惑）
3. **排版与视觉节奏专项打磨**：
   - 统一全站卡片头部为「左侧：`13px Bold` 专业主标题 + `?` 口径图标 + `11px` 单行灰字副标题；右侧：单枚状态徽标（不换行、不挤压）」；
   - 统一 KPI 卡片 4 栏间距、字号梯度（标签 `11px` → 核心数值 `20px tabular-nums` → 辅助定性结论 `11px`），确保中英文混排、正负号对齐、移动端 390px 与桌面端 1440px 均呼吸感舒展、零拥挤、零折行错位；
   - 为关键操作按钮补充清晰的操作结果预期提示（如「记录资金流水（用于核算真实年化 XIRR）」、「冻结当前快照（建立调仓前对照基准）」）。

---

## 四、独立 Jetpack Compose 原生 Android 仓库开发文档规划

生成 [docs/ANDROID_NATIVE_COMPOSE_DEV_GUIDE.md](../../ANDROID_NATIVE_COMPOSE_DEV_GUIDE.md)，包含：
1. 独立仓库架构（Kotlin + Jetpack Compose + Material 3 + Rust `agy2-core` UniFFI/JNI 绑定）；
2. **主仓库能力自动同步协议**：如何通过 Git Submodule / Release Tag 锁定 `agy2-core`、API 路由契约映射表（35+ 路由）、自动化契约差异检查脚本，确保主仓库每新增一个能力，独立原生仓库都能第一时间按清单对齐更新；
3. **无痛覆盖迁移契约**：沿用 `com.agy2.fundadvisory` 包名、永久签名密钥与 `ledgers_mobile.json` 存储路径，实现未来从 Tauri 版到纯原生 Compose 版的零数据丢失无缝升级。
