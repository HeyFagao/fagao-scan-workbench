# GitHub 发行回读记录

## v0.7.0-dev.21

番茄小说与番茄短篇推荐新增 16 项公开深度遥测指标、黑马指数与实时赛道开书洞见看板，顶部栏新增版本升级公告入口。

- 单书列表与详情栏新增评分、催更、14天与30天在读、14天与累计书架、累计点击、点评人数、14天与30天在听、作者等级与开书本数、冷启动策略组、冷启动审核状态、风险等级及 IP 改编标记。
- 番茄榜单顶部提供可折叠的实时赛道量化洞见看板，本地确定性计算赛道热度与拥挤度状态灯、新人突围率、14天在读中位数、平均读架转化率、听书渗透率、冷启动分组占比与开书切入建议。
- 支持按潜力黑马、新人突围、主流冷启动组、高听书盘一键筛选，支持按 14天在读、14天书架、催更数、黑马指数、读架转化率排序，并清晰保留每本书的原榜名次。
- 顶部导航栏新增「升级公告」入口与未读红点提示，完整适配浅色、护眼、深色及跟随系统四种外观。

核心继续在用户电脑运行，不增加第三方 Python 依赖，原有收藏、正文、报告与本机保护保持不变。更新沿用原 WorkBuddy 安装说明。

固定源码归档执行 1000 项 Python 回归（按系统或主动启用条件跳过 2 项），其余通过；国内、海外、会员、四主题外观与新增来源界面验证及凭据扫描全部通过。[Windows 原生验收](https://github.com/HeyFagao/fagao-scan-workbench/actions/runs/49771830895)完成中文路径新装、重复安装、三模块 DPAPI 封装、合成设备凭据迁移、完整性拒绝、同版本修复和 dev.20 → dev.21 升级保留资料，并执行 312 项后端回归及 12 项新来源界面测试。Mac 隔离环境完成官方 dev.20 → dev.21 原地升级、macOS Keychain 三模块封装校验、收藏与投稿草稿保留及真实 Chrome 四主题零溢出零报错核验。

本次固定源码提交为 `982a1681620a5d73359c62117bf2748a3b3ca6db`。

## v0.7.0-dev.20

知乎盐选加入热度、口碑和推荐榜，按来源真实题材展示封面、标题与简介，保留首批范围和来源位置；旧知乎短篇历史继续可查。不取得付费正文。

- 设备凭据使用 macOS 钥匙串或 Windows DPAPI 保护，原有账号资料保留。
- 官方安装对三个本机关键模块封装，并在受控工作台与 CLI 入口检查程序完整性。
- 损坏程序可使用可信的同版本归档修复，保留隔离备份和原资料；健康重复安装不重新封装。
- 修复 Windows 中文路径下的安装和受控入口输出。

核心继续在用户电脑运行，旧数据库不批量转换。更新沿用原 WorkBuddy 安装说明。

固定源码归档执行 994 项 Python 回归（按系统或主动启用条件跳过 2 项），其余通过；国内、海外、会员和新增来源界面验证及凭据扫描通过。[Windows 原生验收](https://github.com/HeyFagao/fagao-scan-workbench/actions/runs/43812894236)完成中文路径新装、重复安装、三模块 DPAPI 封装、合成设备凭据迁移、完整性拒绝、同版本修复和 dev.19 升级保留资料，并执行 306 项后端回归及 12 项新来源界面测试。真实浏览器与 DPAPI 单项均通过且未跳过，POSIX 专用清理用例在 Windows 正常跳过。

真实 Mac 已按公开发行清单完成官方 dev.19 → dev.20 升级，程序完整性校验、固定工作台入口和固定 CLI 复用通过。三模块的本机封装使用 macOS Keychain 保护密钥；设备凭据安全状态为 `protected=true`、`provider=macos-keychain`、`legacy_plaintext=false`。升级前既有记录按 ID 清单核对全部保留，未进行正文及报告全文逐字节审计。

实际内置浏览器核对知乎盐选首批 8 张封面加载、标题和简介，以及旧知乎榜单 83 条记录和双向入口，均通过；该次页面控制台警告与错误均为 0。

本次固定源码提交为 `6766b72d0068a24778296a865e068947437d9fab`。

## v0.7.0-dev.19

红果短剧新增综合、真人、漫剧和 AI 四类官方热播榜，作品列表展示真实封面、标题、简介及来源指标。

- 番茄短篇推荐支持按 99 个题材浏览，展示封面、简介和来源提供的互动数据。
- 新增点众短篇与书旗小说的官方榜单入口，保留各自的榜型、名次或列表位置和采集范围。
- 七猫每榜默认收录前 50 本，并以 50 本为上限。
- 番茄、七猫作品可查看已有同范围快照形成的名次和指标变化；历史不足时显示实际观察范围。

当前各来源的实测覆盖和限制见版本内 docs/platforms.md 与 docs/acceptance.md。升级使用原 WorkBuddy 安装说明，原有资料保存在本机。

固定源码归档已完成 873 项 Python 回归（默认关闭的隔离浏览器用例另行实测），国内、海外、会员与新增来源界面验证及凭据扫描通过。[Windows 原生验收](https://github.com/HeyFagao/fagao-scan-workbench/actions/runs/43801022822)完成新装、入口、重复安装与资料保留检查，并执行 93 项来源后端回归和 8 项新增界面测试；真实浏览器本地 DOM 采集用例通过且未跳过，POSIX 专用清理用例在 Windows 正常跳过。

本次固定源码提交为 `fdaae7adfb90a388e23f60df1f2a1eb6e6c6c88f`。

## v0.7.0-dev.18

打开「发糕扫榜工作台」，选择平台后即可切换当前频道的分类与榜单。番茄在首次打开时即可选择女频或男频的新书题材；切换频道、榜型和周期后，工作台会按所选条件读取对应榜目。国内长篇和 Royal Road 补充了能够核对来源的榜单选项。各平台收录范围见版本内的 `docs/platforms.md`。

使用仓库首页的 WorkBuddy 安装指令即可原地升级，保留已有资料与设置。

本次固定源码提交为 `53f8169cfb5585e151e9698baadbcf48858ef45c`。

## v0.7.0-dev.17

发糕扫榜工作台的 GitHub 官方分发入口使用仓库编号 `1452172195` 核验。安装及更新时使用该仓库当前名称，投稿组件和榜单可识别更名前后的固定下载地址。

当前发行源码 `3b9dc0a979dbbd86d8c72414dd833299b9eb6788`。可继续按官网扫榜页的说明安装或更新。Windows 已验证全新安装、旧版电脑资料保留、投稿附件和五榜下载。[Windows 原生验收](https://github.com/HeyFagao/fagao-scan-workbench/actions/runs/43212967769)

[改名前的 Windows 兼容验收](https://github.com/HeyFagao/fagao-scan-workbench/actions/runs/43211790281)

## v0.7.0-dev.16

工作台「长篇」增加飞卢小说网、七猫中文网、晋江文学城和纵横中文网。选择平台与该站提供的榜单后即可更新，按源站名次最多保存前 100 本，可收藏作品并打开原站详情。

已安装的用户可以继续把原安装说明交给 WorkBuddy 更新。个人收藏与本机设置保留。

[Windows 新设备安装和长篇榜单验收](https://github.com/ShiQi-Han03/fagao-scan-workbench/actions/runs/43192178092)

本次固定提交为 `a643a95d48f7c1b182f31e32f814d9a6091dbe37`。

## v0.7.0-dev.15

改善从网页打开「小说投稿」时的进度与错误提示。Windows 工作台可识别需要修复的投稿组件，沿用原 WorkBuddy 安装指令即可修复并保留草稿和已有设置。

Windows 验收覆盖空稿启动、再次从网页打开已最小化或收到托盘的投稿窗口，以及组件修复。使用原工作台安装说明即可获取此版。

[Windows 3.11 与 3.12 验收](https://github.com/ShiQi-Han03/fagao-scan-workbench/actions/runs/43174953818) · [Windows 匿名安装验收](https://github.com/ShiQi-Han03/fagao-scan-workbench/actions/runs/43174985045)

本次固定提交为 `9e6caa11090410bcca876d312b4efeed78738098`。

## v0.7.0-dev.14

首次打开红果热播榜等榜单时，如果主文件地址无法连接，工作台会自动通过备用地址读取同一份已校验的榜单。已连接账号可在「漫剧 → 红果热播榜」点「更新榜单」。

继续使用原 WorkBuddy 安装说明即可更新。小说投稿沿用 dev.13 的三份已校验组件。

[Windows 3.11 与 3.12 验收](https://github.com/ShiQi-Han03/fagao-scan-workbench/actions/runs/43156979456) · [Windows 匿名安装验收](https://github.com/ShiQi-Han03/fagao-scan-workbench/actions/runs/43157045712)

本次固定提交为 `31fe8d65effa0d36b04f353dfdfa3a9e7e80a4fa`。Windows 两套 Python 环境均在空缓存下实测主地址断开后从备用地址下载红果榜官方密文，10,148 字节且哈希与发布记录相符；已验收授权后校验、解密及缓存写入。

## v0.7.0-dev.13

发糕扫榜工作台 `0.7.0-dev.13` 将小说投稿并入原 WorkBuddy 安装流程。可从工作台顶部使用本机草稿，带入投稿助手后由作者选择收件人并核对自检邮件。[使用说明](local-submissions.md)

发行源码为 `676c3c827245376f54e069cf25d4f7d5eca88c29`。默认分支的[安装清单](../install-release.json)提供版本、固定提交、安装器、源码以及投稿组件的 SHA-256。Apple Silicon Mac、Intel Mac 和 Windows x64 分别使用该发行的对应组件。[GitHub 发行](https://github.com/ShiQi-Han03/fagao-scan-workbench/releases/tag/v0.7.0-dev.13)

在 macOS 及两套 Windows Python 环境，验收覆盖首次安装、从 dev.12 升级、重复安装、草稿保留以及从浏览器将作品名、笔名、邮件主题和正文交接给实际投稿窗口。初装的编辑名单有 226 个启用的联系渠道，本次投稿默认选中 0 个收件人。升级保留作者自己设置的启停状态。[Windows 原生验收](https://github.com/ShiQi-Han03/fagao-scan-workbench/actions/runs/43054370640)

通过公开的固定 GitHub 发行链接，在独立的 Windows 运行器使用原安装器匿名下载并校验组件，打开投稿窗口接受草稿。测试使用合成草稿，真实对外投递数量为零。[Windows 公开下载核验](https://github.com/ShiQi-Han03/fagao-scan-workbench/actions/runs/43055286886) · [源码凭据扫描](https://github.com/ShiQi-Han03/fagao-scan-workbench/actions/runs/43054370550)
