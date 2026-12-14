# 客户反馈分流 Agent

面向 SaaS 客服和产品运营，帮助经办人判断一条反馈应该关联已有工单、继续补充信息，还是建议新建工单。演示库包含 30 条公开的 VS Code 集成终端工单。

**一次补充怎样改变判断？** 在多轮评估 T07 中，用户最初只说“命令结束后少了一部分输出”。首位候选是分屏渲染问题 [#239917](https://github.com/microsoft/vscode/issues/239917)。追问后，用户补充了 Windows 版本、NVDA 和 Alt+F2 操作。程序重新检索，定位到辅助功能缓冲区无法查看早期输出的 [#254047](https://github.com/microsoft/vscode/issues/254047)。

[2.0 发布说明](RELEASE_NOTES.md) · [多轮实测](eval/dialogue_results.md) · [工作流与状态](docs/v2-conversation.md) · [数据来源](data/README.md)

## 快速体验

使用 Python 3.12 或 3.13。下载源码并解压，进入含 `app.py` 和 `requirements.txt` 的目录运行以下命令。

```bash
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

打开终端显示的 **Local URL**。选择 **Example → #293585 → Offline rules**，点击 **Run triage**。离线模式会列出候选、建议和交接草稿。选择 **New feedback** 可以输入自己的英文反馈。

<details>
<summary>查看首版 Windows 网页截图</summary>

![离线规则建议先确认输入字符是否可见](docs/images/offline-demo.png)

![Gemini 的追问与判断依据](docs/images/gemini-demo.png)

</details>

### 无需密钥的多轮演示

在项目目录另开一个终端，任选一条命令运行。演示使用预设答复与判断，实际执行检索、暂停和恢复。观察每轮候选顺序和结束状态。

| 命令 | 演示内容 |
| --- | --- |
| `python dialogue_demo.py link` | 补齐复现条件，建议关联历史工单 |
| `python dialogue_demo.py new` | 发现新的扩展触发条件，建议新建 |
| `python dialogue_demo.py unknown` | 用户连续两次无法确认，继续等待 |
| `python dialogue_demo.py correction` | 更正先前回答，按新事实重新检索 |

### 用 Gemini 继续对话

在启动应用的终端设置 `GEMINI_API_KEY`。Windows PowerShell 可以隐藏输入，已启动的应用先按 Ctrl+C 停止。

```powershell
$env:GEMINI_API_KEY = [System.Net.NetworkCredential]::new("", (Read-Host "Gemini API Key" -AsSecureString)).Password
python -m streamlit run app.py
```

1. 选择 **Example → #293585 → Gemini**，点击 **Run triage** 创建会话。样例描述集成终端打开后运行命令没有输出。
2. 在 **Your answer** 用中文或英文补充信息，点击 **Submit answer** 继续原会话。可用“键入字符不可见，只能看到光标闪烁”测试，再按实际问题补充[模拟环境和复现步骤](docs/v2-conversation.md#gemini-自然语言续答)。
3. 从 **Current details** 查看最新事实，从 **Conversation history** 核对更正记录。信息仍不足时可以停在当前问题，稍后继续。
4. 形成建议后，编辑 **Handoff summary**，点击输入框外保存修改。**Confirm handoff** 将本地会话标记为完成。关联或新建外部工单由经办人执行。

默认模型为 `gemini-3.5-flash-lite`，使用 `GEMINI_MODEL` 可指定支持结构化输出的模型。请求失败时，**Retry saved step** 从失败步骤继续，**Run offline rules** 使用当前已确认事实做一次离线判断。

**恢复会话**　刷新或重启后从 **Conversation** 选择原记录。网页将已提交答复、当前进度和草稿保存在 `runs/conversations.sqlite`。同一数据库共用历史列表，适合本机演示。可以用 `TRIAGE_DB_PATH` 指定路径。更换项目目录时先停止应用，再复制原来的 `runs/`。

命令行也支持多轮输入。运行 `python dialogue.py 293585`，输入 `/quit` 退出并保存 JSON。跨进程继续答复请使用网页的 **Conversation**。

## 工作流程

```mermaid
flowchart TD
    A["接收反馈"] --> B["按最新事实检索历史工单"]
    B --> C{"比较症状、触发条件和环境"}
    C -->|关键信息不足| D["提出问题并保存进度"]
    D -->|收到补充或更正| E["更新事实与来源轮次"]
    E --> B
    C -->|证据匹配| F["建议关联已有工单"]
    C -->|信息充分且无可信匹配| G["建议新建工单"]
    F --> H["人工核对并确认交接"]
    G --> H
```

| 模块 | 职责 |
| --- | --- |
| [history.py](history.py) / [triage.py](triage.py) | 固定首次反馈时间，用 TF-IDF 和余弦相似度检索当时可见的工单，最多返回三条正分候选 |
| [conversation.py](conversation.py) / [model_review.py](model_review.py) | 记录事实来源，提取答复中的更正，校验结构化判断与证据编号 |
| [workflow.py](workflow.py) / [conversation_store.py](conversation_store.py) | 用 LangGraph 编排追问循环，用 SQLite 保存检查点与页面信息 |
| [app.py](app.py) / [conversation_ui.py](conversation_ui.py) | 展示候选、历史、可编辑摘要与人工确认入口 |

## 评估与复现

**2.0 多轮验收**　Gemini 对 12 组模拟反馈进行分批回放。4 组正确关联、4 组建议新建、4 组保持等待。8 组形成建议的答复轮数中位数为 2.5。T01–T09 沿用修复前的成功记录，T10–T12 用修复后的代码复测。[逐例结果与局限](eval/dialogue_results.md)

**首版单轮对照**　另一组 12 条冻结反馈上，离线动作正确 4/12，Gemini 动作正确 10/12。两组评估分别检查首次建议和补充信息后的处理结果，样例与评分条件不同。[首版评估](eval/day10_results.md)

```bash
python -m unittest discover -s tests -v
python triage.py 293585
python evaluate.py --output offline-results.json
python evaluate_dialogue.py
```

GitHub Actions 在 Windows、Linux 和 Python 3.12、3.13 的四种组合上执行离线检查。在线复跑需要配置密钥，另存报告可保留已有结果。

```bash
python evaluate_dialogue.py --online --output runs/my-evaluation.json
```

中断后在原命令末尾添加 `--resume`。[评分、限流与续测](eval/dialogue_holdout.md) · [首版回归门槛](docs/day14-verification.md)

## 版本与许可

[2.0 版本说明](RELEASE_NOTES.md) · [v0.1.0 首版发布页](https://github.com/takahashifuwari/feedback-triage-agent/releases/tag/v0.1.0) · [MIT 许可证](LICENSE)

## 开发记录

<details>
<summary>展开首版 Day 1–15</summary>

| 阶段 | 进度 |
| --- | --- |
| Day 1 | 确定业务范围、三类分流建议和演示案例。[PR #1](https://github.com/takahashifuwari/feedback-triage-agent/pull/1) |
| Day 2 | 整理 4 条种子工单、4 条练习反馈和 4 条参考答案。[PR #2](https://github.com/takahashifuwari/feedback-triage-agent/pull/2) |
| Day 3 | 补到 30 条候选并按提交时间过滤。用 `python history.py 293585` 可复跑，30 条中有 28 条早于该反馈。 |
| Day 4 | 加入 TF-IDF 和分流规则。开发样例 #303822 的参考工单 #303202 排第七，未进前三。 |
| Day 5 | 跑通离线演示，验证动作类别及关联编号。 |
| Day 6 | 接入 Gemini，返回证据和追问。 |
| Day 7 | 搭建 Streamlit 网页并完成 Windows 上的离线和 Gemini 验证。 |
| Day 8 | 加入离线重试、空候选提示和可编辑的交接摘要。 |
| Day 9 | 冻结 12 条独立评估反馈及参考答案。 |
| Day 10 | 复跑离线规则与 Gemini，记录逐例结果和失败原因。 |
| Day 11 | 整理快速开始、演示截图、评估复现说明。 |
| Day 12 | 在全新的 Python 环境完成安装、启动与离线评估，16 项测试通过。 |
| Day 13 | 准备首版许可证与发布说明。 |
| Day 14 | 加入跨环境自动验收与冻结评估回归门槛，PR #14 已合并，本机验收通过。 |
| Day 15 | 核对 main 四组验收并归档逐例结果与依赖版本，准备首版发布。[发布记录](docs/day15-release.md) |

</details>
