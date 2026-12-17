# EvoLingua

EvoLingua 是一个以本机服务为核心的 Edge 双语阅读扩展。它在原网页上逐段显示译文，也支持只翻译选区。你可以使用自己的模型服务，并通过 Dashboard 管理术语、缓存和文档语境记忆。

**当前开发版本 0.1.3**

## 主要创新点

- **同系列文档之间能接上语境。** 开启自动记忆后，扩展从已翻译的正文里积累明确的缩写定义和词义线索。例如读过定义了 `Server-Sent Events (SSE)` 的一页，下一页短句缺少上下文时，译文可以参考这个全称。记忆保存在本机，可在 Dashboard 查看来源和删除。同一个词在新证据里出现冲突时，对应记忆会停用。
- **用户术语贯通三个翻译入口。** 保存自己认可的译法后，整页翻译、划词和 Dashboard 试译都会优先应用命中的词条。修改一条术语时，只影响实际使用它的翻译。
- **译文缓存跟随实际生效的翻译条件。** SQLite 精确缓存只把本次使用的术语和语境提示计入缓存键。无关记忆的改动仍可复用原缓存。相关设置在模型等待期间变化时，页面会提示重译，旧结果不会进入缓存。发现缓存译文不准确时，也可在 Dashboard 单独移除。

文档记忆默认关闭。当前验证覆盖原文证据提取、同系列跨页召回、重启恢复和在途撤回。真实阅读中的译文改善仍需更多样本衡量。详细范围见 [VALIDATION.md](VALIDATION.md)。

## 界面预览

**网页双语阅读**保留原文和代码块，译文就在对应段落下方。

![EvoLingua 网页双语阅读与控制条](artifacts/bilingual-reading.png)

**划词翻译**在当前页显示选区及译文。

![EvoLingua 划词卡片](artifacts/selection-reading.png)

**自动记忆**显示已生效的缩写定义、文档范围和证据页。

![Dashboard 文档语境记忆](artifacts/dashboard-learning.png)

[Dashboard 桌面首页](artifacts/dashboard-desktop.png) · [窄屏用户术语](artifacts/dashboard-mobile.png) · [精确缓存管理](artifacts/dashboard-cache.png)

截图由当前扩展和本机 FastAPI 在隔离 Edge 中生成，使用示例文档、临时 SQLite 和模拟模型译文。

## 使用方法

### 1. 准备扩展文件和 API Key

使用前需要：

- Microsoft Edge 桌面浏览器。
- 已下载或克隆的本项目源码。
- Python 环境，并安装 `backend/requirements.txt` 中的后端依赖。
- 可用的模型服务配置。默认使用 DeepSeek 的 OpenAI 兼容接口；云服务需要自己的 API Key 和可用额度，Ollama 可不填 Key，但需运行对应模型服务。

**翻译期间需要运行本机 Python 服务。** Windows 用户可设置 Dashboard 的「启动本机后端」按钮。使用扩展本身不需要 Node.js 或 npm。它们用于后面的开发检查。

获取项目文件可以采用任一方式：

- **下载 ZIP**：在本仓库页面点击「Code → Download ZIP」，下载后先解压。
- **使用 Git**：克隆本仓库，然后打开克隆得到的项目文件夹。

无论文件夹名称是什么，都以其中能直接看到 `manifest.json`、`background.js`、`dashboard.html` 为准。不要选择 ZIP 压缩包，也不要选择项目外层、尚未包含这些文件的目录。

建议先把解压后的项目放到准备长期保留的位置。Edge 会从该文件夹加载扩展，安装后移动或删除文件夹会导致扩展无法正常使用。

API Key 可在 [DeepSeek 开放平台](https://platform.deepseek.com/)创建。插件需要的是 API Key，不是 DeepSeek 网页聊天的登录密码。将 Key 留在本机使用，不要填入源码或上传到仓库。

### 2. 在 Edge 中安装

1. 打开 Edge，在地址栏输入 `edge://extensions/` 并回车。
2. 在扩展管理页面开启「开发人员模式」。
3. 点击「加载解压缩的扩展」。
4. 选择上一步找到的、直接包含 `manifest.json` 的项目目录。
5. 确认页面出现「EvoLingua」扩展卡片，并且扩展处于启用状态。
6. 打开地址栏旁的扩展菜单，找到「EvoLingua」。可将它显示或固定到工具栏，方便之后点击；具体名称可能随 Edge 版本变化。

安装方式可参考 [Microsoft Edge 官方侧载说明](https://learn.microsoft.com/en-us/microsoft-edge/extensions/getting-started/extension-sideloading)。当前使用的是加载源码目录的方式，无需将扩展打包成 `.crx`。

**安装成功的标志**：点击「EvoLingua」图标，可以看到包含「翻译当前页面」和「打开阅读工作台」的快捷弹窗。

### 3. 在 Dashboard 保存模型配置

手动启动后端时，可以在项目根目录安装 Python 后端依赖。

```powershell
python -m pip install -r backend/requirements.txt
```

Windows 首次使用时，进入 Dashboard 的「模型连接」，展开「首次使用：设置 Windows 后端」。点击「复制扩展 ID」，在资源管理器中双击「配置本机后端.cmd」或 [setup_backend_launcher.cmd](setup_backend_launcher.cmd)。脚本会寻找 Python 3.10 或以上版本，在项目内创建 `.venv` 并安装后端依赖。首次设置可能需要联网。随后按提示粘贴扩展 ID，输错可重新输入。看到「设置完成」后回到 Dashboard 点击启动。这是当前 Windows 用户的一次性设置，项目目录、Python 路径或扩展 ID 变化后重新设置。

日常使用时，在 Dashboard 的「模型连接」页点击「启动本机后端」。若 Edge 询问是否打开本机程序，允许后等待状态显示「本机后端已连接」。页面提供「检查连接」，启动超时会展开设置步骤和排查方法。启动日志位于 `%LOCALAPPDATA%\EvoLingua\backend-start.log`。也可从项目根目录手动运行 `python -B -m backend.service`。

需要单独试译 Python 后端时，在浏览器打开 `http://127.0.0.1:8765/docs`，展开 `POST /translate`，点击 **Try it out**，填写原文、目标语言、模型和接口配置后点击 **Execute**。

1. 点击工具栏或扩展菜单中的「EvoLingua」。
2. 点击「打开阅读工作台」，浏览器会打开独立的管理标签页。
3. 在侧栏进入「模型连接」，填写以下配置：

| 配置项 | 如何填写 |
| --- | --- |
| 接口类型 | 默认 `openai`，表示 OpenAI 兼容协议；也支持 Claude、Gemini 和 Ollama |
| Base URL | 填写对应服务的 HTTP / HTTPS 地址；默认 `https://api.deepseek.com`，可按所选服务修改 |
| API Key | 云服务填写自己的 Key，默认隐藏，可点击「显示」核对；Ollama 可留空 |
| 模型名称 | 首次使用可保留项目默认值 `deepseek-flash`；如需更换，请使用账户支持的模型名称 |
| 目标语言 | 选择希望得到的译文语言，例如「简体中文」 |

4. 点击「保存并测试连接」。此操作会先保存当前表单，再发送一个简短的翻译请求。
5. 等待状态显示「连接测试通过」。如果失败，页面会给出 Key、余额、网络、模型或服务异常等提示，按提示修正后重新测试。

「保存配置」只保存设置，不验证连接是否可用；状态显示「配置已保存」不等于连接测试已经通过。修改表单后，请再次点击保存，文本试译和网页翻译使用的是已保存的设置。

连接测试始终调用模型；未命中或跳过缓存的翻译也会调用模型，按所选服务的规则产生用量。接口类型、Base URL 和模型按 Dashboard 配置使用。默认 DeepSeek 的模型及账户状态可查阅 [DeepSeek 官方文档](https://api-docs.deepseek.com/)及开放平台。

### 4. 先完成一次文本试译

建议先在 Dashboard 检查短文本，再尝试翻译整篇网页：

1. 在工作台导航进入「文本试译」。
2. 保留内置示例，或在左侧「原文」输入一小段英文。单次最多 5,000 字符。
3. 点击「开始翻译」。工作台会先保存当前模型配置。若配置有缺项，会切到「模型连接」提示补全。
4. 等待状态从「翻译中…」变为「翻译完成」，右侧「译文」应显示所选目标语言的结果。

可以用下面的句子进行首次测试：

```text
A reliable agent needs clear context and a well-defined tool contract.
```

具体译法由模型决定。当前右侧结果为只读，不提供纠正保存；再次点击「开始翻译」会重新请求 API。

如果短文本也翻译失败，先解决连接或配置问题，再进行网页翻译。

### 5. 翻译当前网页

1. 新建或切换到一个普通英文网页，例如技术文档、博客文章或 GitHub README。
2. 确保当前激活的标签页是要翻译的文章，而不是 Dashboard、扩展管理页或 PDF 阅读器。
3. 点击「EvoLingua」图标，再点击「翻译当前页面」。
4. 快捷弹窗会关闭，网页右下角应出现「译」悬浮球及「EvoLingua · 整页翻译」面板。
5. 等待译文逐段出现。当前屏幕内的正文优先，其余已展示、滚动可达的正文随后处理，无需先滚动到每一段；折叠或隐藏内容在展开、显示或加载后再处理。

默认保留原文，译文以左侧细线区分。控制条显示当前保留的正文与界面译文记录数；文章较长时，可以先阅读已完成的部分。动态新增或发生文字变化的正文也会重新检查，已展示且正常滚动可达的内容可以进入翻译，无需先滚动到每一段。网页重建相同原文、移除译文节点时，会恢复已有译文而不重新请求模型。

如果没有出现控制条，请先刷新文章，再重新点击插件。若提示页面不允许运行，请换一个普通 HTTP / HTTPS 网页，参见下方「限制与排查」。

#### 划词翻译

打开英文网页，在扩展弹窗点「启用划词翻译」。选中文字后，点击选区旁的「翻译」，卡片会显示选中的原文和对应译文。选区可以是一个词、短语或句子。划词仅在当前网页启用。再次打开扩展弹窗可以点「关闭划词翻译」，停止监听选区并移除卡片；刷新或打开新网页后可重新启用。

点击时才发送选中文本。对于同一段落中的选区，扩展可同时发送最多 600 字符的段内上下文帮助判断词义；结果只对应选中的文字，划词请求跳过整页缓存。

### 6. 使用阅读控制条

| 按钮或状态 | 使用方式与实际行为 |
| --- | --- |
| 暂停 | 暂停后续段落处理；当前已经发送的请求仍可能完成并显示译文 |
| 继续 | 从剩余内容继续，并重新处理失败任务；因错误暂停时，先修正问题，再点击继续 |
| 重试失败 | 有未解决的失败任务时显示；重新处理失败内容，不重复请求仍有效的译文 |
| 仅译文 | 隐藏已翻译段落的原文，方便阅读译文 |
| 双语对照 | 重新显示已翻译段落的原文 |
| 恢复原文 | 移除本次插入的译文，停止处理并收起面板，保留悬浮球 |
| 右上角 × | 收起面板，保留悬浮球；翻译任务仍会继续，不等于暂停 |
| 「译」悬浮球 | 空闲时点击开始整页翻译，翻译期间点击展开或收起面板。按住拖动可调整当前位置。 |
| 当前已展示内容处理完成 | 当前可处理任务已结束且没有待重试的失败任务；展开、显示或加载新内容后继续检查 |
| 部分内容翻译失败 | 保留失败任务，点击「重试失败」处理；普通滚动不会反复提交相同的失败任务 |

扩展弹窗的「在网页上保持悬浮球」默认关闭。开启后，已授权的普通网页会自动显示一个空闲悬浮球，点击才开始翻译。关闭后，新页面不再自动显示，当前正在翻译的页面仍可使用控制球。翻译期间收起再展开面板会延续当前进度。

点击「恢复原文」后，页面回到原文，悬浮球留在当前位置。再次点击悬浮球即可开始新的翻译。上一轮已发送的 API 请求仍可能完成并产生用量，旧结果会被忽略。

### 7. 更改目标语言或模型

为避免同一篇文章混用不同配置，建议按以下顺序操作：

1. 在文章页面点击「恢复原文」。
2. 打开阅读工作台，修改目标语言、模型名称或 API Key。
3. 点击「保存配置」或「保存并测试连接」。更换 Key 或模型后，建议测试连接。
4. 回到文章，重新点击「翻译当前页面」。

已经显示的译文不会因为设置改变而自动更新。开启缓存后，相同页面、原文、上下文、目标语言、接口类型、服务地址、模型及翻译规则可以复用未过期译文；目标语言或模型等缓存条件改变时按新条件查询。API Key 不参与缓存键，单独更换 Key 不会使已有缓存失效。

### 8. 更新、关闭或移除扩展

**更新源码后**：

1. 将项目文件更新到新版本，并尽量保留原加载目录。
2. 打开 `edge://extensions/`，找到「EvoLingua」卡片。
3. 点击「重新加载」或刷新图标。
4. 刷新已打开的文章页面，再点击插件开始翻译；已打开的 Dashboard 也应刷新。

通常无需卸载再安装。若重新加载后遇到连接中断，先刷新相关标签页再试。

**临时关闭**：先在已翻译页面恢复原文，再到扩展管理页关闭「EvoLingua」的启用开关；重新启用后刷新网页再使用。

**移除扩展**：在扩展管理页点击「移除」。卸载会删除本地保存的连接配置，重新安装后需要重新填写 API Key。

### 首次使用的最短检查顺序

> 安装后端依赖并启动 Python 服务 → 加载扩展 → 打开阅读工作台 → 保存并测试连接 → 完成一次文本试译 → 切到英文文章 → 翻译当前页面 → 检查双语显示 → 恢复原文。

先跑通这一流程，再尝试长文章和动态页面，便于定位问题发生在连接、文本翻译还是网页处理环节。

## 第一版包含什么

- 接口类型、服务地址、API Key、模型名称和目标语言配置，支持连接测试。
- 整页已展示、滚动可达的正文、标题和列表逐段双语翻译；导航、按钮、链接及表单说明采用原位文字替换。
- 保留原文、链接和富文本结构，保留代码块和用户输入值，空输入框的提示文字可翻译。
- 屏幕外但滚动可达的内容进入队列；隐藏文字、未展开内容和固定裁剪后无法滚动到达的内容不发送。
- 翻译可见的导航、菜单、按钮、表单说明和空输入框提示文字，不改写用户输入内容。
- 原生下拉框只翻译当前显示的选中项；切换后处理新选中项，不读取整张选项表。选项提交值保持不变。
- 可点击和拖动的悬浮球，支持展开与收起阅读面板。
- 独立 Dashboard 和工具栏快捷弹窗。
- 加载状态、常见 API 错误提示、连续错误暂停和失败任务重试；扩展等待上限为普通模型 35 秒、Ollama 130 秒。
- 正文翻译携带已展示且滚动可达的小节标题和前一段原文，回复前检查页面地址、原文和上下文是否仍有效。
- 本机 SQLite 精确缓存，支持开关、清空、7 天有效期和 5,000 条记录容量清理。

目标语言可选简体中文、繁体中文、英语和日语。请求串行处理，发送前会再次确认段落仍已展示且正常滚动可达。翻译以段落为单位，不逐行截断：段落的一部分出现在屏幕内时，可能翻译该段完整的可见正文文本，但其中隐藏的子节点不会纳入。已展示的屏幕外段落也会处理；翻译仍串行执行，长页面可能产生更多模型用量。

单纯滚动不会取消已展示正文的队列或丢弃有效回复，屏幕外也可插入译文；被隐藏、折叠或原文、上下文、页面地址变化时仍检查并丢弃失效结果。正文采用双语插入；紧凑界面控件只替换已有文本节点或显示标签，不向控件内追加译文容器。「仅译文 / 双语对照」只控制正文显示，界面文字在点击「恢复原文」时一起还原。用户输入的值、文本编辑区和代码不会被翻译。

**缓存命中时不调用模型。** 页面刷新或恢复原文后再次翻译，仍会请求本机 Python 服务；如果缓存已开启且条件相同、记录未过期，就直接返回缓存译文。连接测试、Dashboard 手动试译，以及缺少有效页面范围或无法确定实际模型地址的请求跳过网页缓存。缓存管理页只浏览当前有效记录。

在 Dashboard 的「用户术语」页可添加、编辑和删除全局词条。填写原词、目标语言和指定译法后，整页翻译、划词和 Dashboard 手动试译都会应用匹配的词条。列表读取和修改沿用下面的 `EVOLINGUA_EXTENSION_ORIGIN` 授权，缓存关闭时术语仍然生效。

在 Dashboard 的「自动记忆」页可开启或关闭文档记忆，也可查看来源和删除记录。整页翻译会从能识别系列的文档中记下明确写出的英文缩写全称，例如 `Server-Sent Events (SSE)`。同系列同版本的后续翻译遇到该缩写且当前上下文缺少定义时，可以参考这条本机记忆。出现相互冲突的定义时停用该缩写记录。已有的表格和 Notebook 词义记忆会随数据库升级保留。

### 管理精确缓存

首次初始化时缓存默认关闭，已有开关状态会随数据库保留。工作台的「翻译缓存」页可以刷新状态、开启或关闭缓存、清空已保存的原文和译文。下方列表显示未过期的条数和译文预览，每页 20 条，按保存时间从新到旧排列。点击一条可查看完整原文和译文。升级前的记录保留译文，并显示「原文尚未保存」。缓存关闭时也可以浏览已有记录。

阅读时可在整页正文的译文旁或划词卡片里点击「标记不准确」，然后按需重译当前段落或选区。标记会把原文、译文和去掉查询参数及锚点的来源地址保存在本机。关闭译文缓存后仍可反馈。

已有缓存也可以在 Dashboard 的缓存详情中标记。标记会移除对应的缓存，其他译文仍可命中。反馈记录独立保留，清空译文缓存只会清除缓存。

Dashboard 的「译文反馈」可展开原文、译文和来源，也可删除反馈及其复核历史。复核时填写改进方案、原错例的候选译文，并用同类新样本比较原策略和候选策略的译文。人工判断结果后，页面按轮次显示错误恢复率和新增错误率。复核只记录和比较译文，不会自动改写正在使用的翻译策略。

Dashboard 按钮启动的后端会自动使用设置时填入的扩展 ID。手动启动时，若需要管理缓存、术语和自动记忆，可在启动 Python 的 PowerShell 中将下面的占位符替换为 `edge://extensions` 中显示的实际 ID。若已手动启动旧进程，先在原终端停止它。

```powershell
$env:EVOLINGUA_EXTENSION_ORIGIN = 'chrome-extension://替换为你的扩展ID'
python -m backend.service
```

也可继续从同源的本机 `http://127.0.0.1:8765/docs` 使用同一组接口：

- `GET /cache/settings`：读取当前开关。
- `PUT /cache/settings`：使用 `{"enabled": true}` 开启，使用 `{"enabled": false}` 关闭。
- `DELETE /cache`：清空已保存的原文和译文，保留当前开关状态。
- `POST /cache/entries/query`：按页读取有效条数和预览，参数为 `{"page": 1}`。
- `POST /cache/entries/detail`：按列表返回的 `id` 读取完整译文和原文（旧记录的原文为 `null`）。这两个浏览接口只读取数据，需要与缓存写入相同的来源授权。

关闭缓存会保留已有记录。默认有效期为保存后 7 天；启动及成功写入后先清理过期记录，再将记录数清理到最多 5,000 条，优先删除最旧记录。空上下文也可以缓存。后端 HTTP 响应包含 `source=model` 或 `source=cache`，扩展界面暂不显示来源。

## 数据与权限

- 扩展本地存储持久化接口类型、服务地址、API Key、模型名称和目标语言。
- API Key 保存在本机扩展存储，不是加密保险箱。存储访问限制为受信任的扩展上下文。
- 扩展把原文、上下文、页面范围、模型配置和 Key 发送到本机 `127.0.0.1:8765`。需要调用模型时，Python 向所选服务提交原文、上下文和本次匹配的术语或语境提示，并使用 Key 认证。
- 正文上下文取已展示且滚动可达的小节标题和前一段原文，合计最多 600 字符。页面 URL 在本机参与缓存匹配、文档范围判断和记忆来源记录。
- Python 在 `%LOCALAPPDATA%/EvoLingua/cache.sqlite3` 保存缓存键摘要、参与缓存的网页原文片段、译文、创建/到期时间和缓存控制状态；原文与译文随同一条记录到期和清理。缓存表不保存上下文、网页地址或 API Key。该数据库独立于扩展存储，卸载扩展不会自动删除它。
- 自动记忆开启后，会在同一 SQLite 文件中保存从已翻译正文提取的定义或词义及来源页。可以在 Dashboard 关闭自动记忆或删除单条记录。
- 扩展无需账号，不上传遥测或同步本机数据。请自行选择适合提交给第三方模型的文本。

| 权限 | 用途 |
| --- | --- |
| `activeTab` | 站点访问设为「仅在单击时允许」时，点击扩展后临时访问当前标签页 |
| `scripting` | 注入页面翻译脚本 |
| `storage` | 保存模型连接配置 |
| `http://*/*`、`https://*/*` | 支持 Edge 的「允许在所有站点上使用」，覆盖普通网页及本机 Python 翻译服务。整页和划词翻译仍从扩展弹窗启动。 |

如果使用过此前版本，本机扩展存储中可能仍有旧术语、缓存与统计；当前版本不读取或更新这些数据，也不会主动删除它们。全新安装没有这些旧数据。卸载扩展会删除其本地存储。

## 限制与排查

| 现象 | 说明或处理方法 |
| --- | --- |
| Edge 内部页或扩展商店无法翻译 | 浏览器限制，请使用普通 HTTP / HTTPS 网页 |
| PDF、图片或字幕未翻译 | 暂不支持 PDF、OCR、字幕、iframe 与 Shadow DOM 内的内容 |
| 有些正文被跳过 | 先滚动到该段或展开内容；包含控件或 flex/grid 的布局不会整块插入译文，改为单独处理可见文字；正文块超过 4,500 字符等情况仍会跳过 |
| Dashboard 文本过长 | 单次试译最多 5,000 字符 |
| Key 无效或余额不足 | 检查 Dashboard 配置与所选模型服务账户 |
| 无法连接本机翻译服务 | 按前面的启动命令运行 Python 服务，确认 `127.0.0.1:8765` 可用 |
| 请求超时或服务繁忙 | 检查网络与模型名称，稍后点击继续重试 |
| 更新扩展后连接异常 | 重新加载扩展，再刷新网页 |
| 恢复原文后仍有 API 用量 | 已发送的请求可能继续完成，但不会再插入译文 |

## 开发验证

在项目根目录执行以下命令。逻辑与后台消息测试仅需 Node.js（已使用 Node.js 24 验证），无需 npm 依赖：

```powershell
npm test
```

浏览器检查额外需要 Playwright 和已安装的 Microsoft Edge。以下命令默认自动定位本机 Edge，无需填写个人安装路径：

```powershell
npm install --no-save --package-lock=false playwright
node tests/browser-smoke.mjs
```

检查 Dashboard 首次引导、剪贴板失败回退、启动超时与恢复、草稿保留及配置/试译流程，可运行 `node tests/browser-smoke.mjs --dashboard-only`。

非标准安装环境可通过 `BROWSER_EXECUTABLE` 指定浏览器可执行文件，通过 `PLAYWRIGHT_MODULE` 指定 Playwright 模块路径；也可使用 `BROWSER_CHANNEL` 选择已安装的浏览器渠道。未设置这些变量时，脚本使用项目可解析的 `playwright` 模块和 `msedge` 渠道，不依赖特定用户目录。

上述浏览器检查使用隔离配置并模拟后台 HTTP 响应，不经过 Python 缓存；截图默认写入 `artifacts/`，可用 `ARTIFACTS_DIR` 指定其他目录。缓存后端核心回归现已固化为 `tests/test_cache.py`；历史真实本机 HTTP 的 Edge 整链路证据保留，部分完整链路临时脚本尚未单独归档。详细日期、结果和限制统一见 [VALIDATION.md](VALIDATION.md)。模拟测试不使用真实 Key 或付费调用；真实 DeepSeek 文本链路、Python 官方教程及 FastAPI 的定向复测已有记录，其余网站与配置仍需按范围补验。

后端回归需要先安装 `backend/requirements.txt`。缓存测试使用真实临时 SQLite 与模拟模型，错误诊断测试使用模拟异常；两者均不访问真实模型服务：

```powershell
python -B -m unittest discover -s tests -p test_cache.py -v
python -B -m unittest discover -s tests -p test_service_errors.py -v
```

首次设置回归位于 `tests/test_backend_setup.py`。真实 Windows 设置与启动联调需 Python Playwright 和已安装的 Edge，使用随机命名的临时协议、项目副本、临时浏览器配置及 SQLite。结束后清理测试注册项和进程。

```powershell
$env:EVOLINGUA_RUN_SETUP_E2E = '1'
python -B -m unittest discover -s tests -p test_backend_setup.py -v
```

整页翻译与恢复的 Python 浏览器回归脚本为 `tests/test_page_translation.py`，需要 Python Playwright（历史执行使用 1.58.0）和已安装的 Edge：

```powershell
python -B -m unittest discover -s tests -p test_page_translation.py -v
```

该脚本使用临时页面、隔离浏览器和模拟响应，不使用真实 Key。

### 固定样本质量与 Token 开销评测

[评测脚本](tests/benchmark_translation.py) 从 Git 提交 `5665a7f` 读取旧版提示词，从当前代码生成新版消息。质量实验使用相同的 DeepSeek 模型和目标语言，直接请求模型。样本的 `context` 有内容时，再运行一组带网页上下文的新版请求。首轮计划为 30 份原文，其中 12 份填入实际随翻译发出的上下文，合计 72 次模型调用。

样本使用 UTF-8 JSONL。每行包含唯一 `id`、`category`、来源 `url`、待译 `text` 和 `checks`，需要额外做上下文对照的行再填 `context`。类别为 `ordinary`、`technical`、`selection` 或 `structure`。下面是一条格式示例，正式评测时使用预先锁定的样本。

```json
{"id":"demo-01","category":"technical","url":"https://example.test/docs/commands","text":"Run the command only after the file exists.","context":"","checks":["保留先有文件、再执行命令的条件"]}
```

在项目根目录运行，使用已安装的 Python 后端依赖和 Node.js。实际请求前在当前终端设置 `DEEPSEEK_API_KEY`。示例路径下的样本和序列文件需在开跑前准备好；`--dry-run` 可以先核对分组和调用数。

```powershell
python -B tests/benchmark_translation.py quality --samples artifacts/benchmark-samples.jsonl --out artifacts/quality-run --dry-run
python -B tests/benchmark_translation.py quality --samples artifacts/benchmark-samples.jsonl --out artifacts/quality-run
python -B tests/benchmark_translation.py report --out artifacts/quality-run
```

质量结果逐次保存在 `quality.json`。同一输入和输出目录再次运行时，只补未完成或失败的请求。人工先看 `review.md`，按其中的规则填 `scores.csv`，再运行 `report` 解盲并汇总 `ΔQ`、错误恢复率、新增错误率和 API 实际返回的 Token。评分前保留 `blind_key.json`，待评分完成再查看。

成本评测读取一个 UTF-8 序列文件，每行是一个样本 ID，可按真实访问顺序重复。选用原本会走整页缓存的样本，划词与手动试译仍按产品规则跳过缓存。脚本对相同序列分别在空的临时 SQLite 上关闭和开启精确缓存，保存请求来源、服务商 Token 和 TSR。PRD 的自适应增量收益需要独立的自适应缓存策略。

```powershell
python -B tests/benchmark_translation.py cost --samples artifacts/benchmark-samples.jsonl --sequence artifacts/benchmark-sequence.txt --out artifacts/cost-run --dry-run
python -B tests/benchmark_translation.py cost --samples artifacts/benchmark-samples.jsonl --sequence artifacts/benchmark-sequence.txt --out artifacts/cost-run
```

## 项目结构

```text
EvoLingua/
├── manifest.json             扩展入口与权限
├── background.js             配置保存、翻译请求与消息校验
├── core.js                   共享默认配置；旧版提示与校验函数仅供遗留测试引用
├── content.js                正文扫描、译文展示与原文恢复
├── selection.js              划词和就近翻译卡片
├── popup.html / popup.js     工具栏快捷入口
├── dashboard.html           Dashboard 页面
├── dashboard.js             页面切换、连接配置、试译、缓存、用户术语和自动记忆
├── ui.css                   界面样式
├── backend/                 Python 服务、模型适配、提示构造、缓存和文档记忆
├── tests/                   前后端逻辑、缓存、错误与浏览器回归
├── artifacts/               验证截图与日志
├── VALIDATION.md            验证记录
└── README.md
```

数据流：弹窗注入内容脚本 → 内容脚本提交原文与上下文 → 扩展后台读取配置、派生页面范围并请求本机 Python → 缓存命中返回或调用模型后有条件保存 → 内容脚本复核有效性并显示译文。Dashboard 试译经过同一本机服务；缺少网页范围时跳过网页缓存。

## 参考资料

- [DeepSeek API 文档](https://api-docs.deepseek.com/)
- [Microsoft Edge 扩展开发文档](https://learn.microsoft.com/en-us/microsoft-edge/extensions/)
