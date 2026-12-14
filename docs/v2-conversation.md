# 2.0 多轮分流约定

## 流程与状态

接收反馈 → 合并事实 → 重新检索 → 判断。`request_info` 进入等待答复；收到答复后回到合并事实，继续循环。`link_existing` 或 `create_new` 生成建议与交接摘要，经办人确认后完成。

| status | 含义 | 下一步 |
| --- | --- | --- |
| reviewing | 处理首次反馈或新的补充信息 | 生成本轮建议 |
| waiting_for_info | 已展示追问，等待用户提供信息 | 收到答复后继续判断 |
| ready_for_review | 已形成关联或新建建议，等待人工确认 | 确认后完成；修改事实则重新判断 |
| completed | 经办人已确认交接结论 | 当前分流完成 |

动作表示系统判断，状态表示会话进度。用户说“不知道”时记录答复，并将相应事实保留在待确认项中。

## 状态字段

`conversation.py` 使用 Python 标准库 TypedDict 定义可序列化的会话状态，并提供创建会话、更新事实和重建查询的函数。每次更新返回独立状态，原始反馈与已保存的历史状态可供追溯。

| 字段 | 约定 |
| --- | --- |
| thread_id / original_feedback | 每条反馈独立会话；保存初始内容和时间，后续答复不覆盖原始反馈 |
| facts | 最新确认事实；null 表示未知，false 表示用户明确否定，两者不同 |
| fact_history | 字段、值和来源轮次；保留初始事实以及之后的更正 |
| turns / round | 逐轮问题、答复原文与事实更新；round 是已提交的答复轮数，首次判断为 0 |
| answered_question_ids | 标记本轮答复中已提供字段更新的问题；未知答复计为已答，事实继续待确认 |
| unresolved_fields | 仍未知或存在冲突、且影响判断的字段；不强求填满所有环境信息 |
| matches / decision | 仅保留最新候选和本轮决策；问题包含 id、字段、正文、提问原因 |
| status / handoff_draft | 会话进度与人工可编辑的交接草稿；新一轮判断后按最新事实重新生成 |

每次补充保存答复原文与已确认的字段更新。用户明确更正时记录新值和来源轮次；当前事实采用最新值，历史保留变化过程。同一份答复可以更新多个字段。部分答复只解除已明确字段的待确认状态，其余项继续保留。

## 检索与判断

1. 将最新症状、触发条件、报错和复现信息用于查询重建，每轮重新排序当前可见的历史库，取前三条正分候选。
2. 时间筛选固定使用 `original_feedback.created_at`。不会因用户晚些时候补充，就检索到初次反馈之后才出现的工单。
3. 当前症状更正时，查询以更正后的事实为准；旧描述只保留为追溯记录，避免相互矛盾的文字同时驱动检索。
4. 关联要求关键症状、触发条件及必要环境有足够一致证据，且无关键冲突；目标必须来自本轮候选。相似度和版本相同不能单独决定关联。
5. 新建要求症状和必要环境明确，并有可跟进的复现步骤或报错；重新检索后仍无可信候选。表述为“当前工单库内未找到可信匹配”，不推断全站没有重复项。
6. 缺少会改变判断的事实时追问 1–2 个具体问题；不重复已解决的问题。未知问题可以换成用户可执行的观察步骤；用户仍无法提供时保持等待，不自动空转调用模型，不按轮数强制新建。

## 开发场景

输入存放在 `eval/dialogue_dev_queries.json`，预期结果独立存放在 `eval/dialogue_dev_expected.json`。输入中的 answer_cards 是人工可提供的答复卡片，不是整包发送给模型的上下文。后续回放仅按实际问题释放相关答复；参考动作、目标编号和预期状态不进入模型输入。

`answer_cards.updates` 保存人工整理的字段更新，供命令行模拟直接恢复图执行。Gemini 接入时从实际答复原文提取字段，`updates` 可用于开发核对。模拟判断器只演示路由，最终动作正确性由独立评估检查。

| 场景 | 初始判断 | 补充路径 | 预期结果 |
| --- | --- | --- | --- |
| dev-link | 先确认输入是否可见 | 键入不可见，再核对干净环境及外部终端表现，并更正环境版本 | 建议关联 #288707，等待经办人确认 |
| dev-new | 先确认输入是否可见 | 字符可见；再明确只有自定义 NeonPaste 扩展开启时清空输出及稳定复现步骤 | 当前库无可信匹配，建议新建 |
| dev-unknown | 先确认输入是否可见 | 用户不在故障机器旁，第二轮仍无法观察 | 保持待补充，不强制关联或新建 |
| dev-correction | 先确认输入是否可见 | 先说可见、随后更正为不可见；再补足环境及复现 | 按最新事实建议关联 #288707，保留更正记录 |

四组均复用开发样例 #293585 的真实初始描述。后续答复全部为人工模拟，包含虚构扩展名与环境更正，不代表原公开工单的真实后续。参考结论用于开发与人工核对，尚不是系统实测。关联场景核对目标的依据来自种子库中 #288707 的症状和复现摘要。

这些场景属于开发集，[多轮验收集](../eval/dialogue_holdout.md) 使用独立的反馈和答复，按关联目标或故障场景与开发案例分开。[查看 Gemini 逐例实测](../eval/dialogue_results.md)。已有单轮冻结评估集保持不变。

## 核心函数

| 函数 | 输入与结果 |
| --- | --- |
| start_conversation(feedback, thread_id=None) | 保存原始反馈，初始化当前事实与第 0 轮来源记录，创建独立会话 ID |
| record_answer(state, questions, answer, updates) | 接收问题、答复原文和结构化更新，增加一轮记录，更新待确认项，进入 reviewing 并清空上一轮候选、建议与交接草稿 |
| build_query(state) | 按最新事实构建 Feedback 格式的检索输入，保留原始编号、链接与首次提交时间 |

`updates` 是已经提取并确认的字段映射，例如 `{"input_visible": False, "shell": "PowerShell"}`。症状更正应同步提供新的 `symptom_summary`。Gemini 入口通过 `extract_facts` 从答复原文提取字段。

查询文本组合最新症状、环境、报错、复现步骤和触发条件；输入可见性分别写为 visible 或 invisible。查询的 title 为空，检索文本集中在 symptom_summary，原始标题保存在 original_feedback 中。接收新答复后，下一轮使用最新查询重新检索。

```python
from conversation import start_conversation, record_answer, build_query
from triage import retrieve

state = start_conversation(feedback)
questions = [{
    "id": "q1", "field": "input_visible",
    "text": "Can you see the characters you type?",
    "reason": "Distinguish hidden input from missing command output.",
}]
state = record_answer(state, questions, "No, the typed characters are invisible.", {
    "input_visible": False,
    "symptom_summary": "The integrated terminal hides typed characters.",
})
matches = retrieve(build_query(state), candidates)
```

`feedback` 与 `candidates` 使用原有工单数据格式。该调用链用于验证事实更新和重新检索。

## LangGraph 循环

`workflow.build_graph(candidates, reviewer, checkpointer=None, extractor=None)` 编译四个节点：search 检索、decide 判断、await_answer 等待答复、handoff 生成交接摘要。reviewer 接收当前 ConversationState，返回 Decision；extractor 接收当前状态、问题和答复原文，返回事实更新。模拟调用直接传入 updates，Gemini 调用通过 extractor 提取。

```mermaid
flowchart TD
    A[重新检索] --> B[判断]
    B -->|需要补充| C[暂停等待答复]
    C -->|恢复并更新事实| A
    B -->|关联或新建| D[生成交接摘要]
```

判断结果是 request_info 时，将状态保存为 waiting_for_info 并调用 interrupt 返回问题。调用方使用相同 thread_id，通过 Command(resume=...) 提供答复和字段更新。事实更新在 interrupt 返回后执行，每次答复增加一轮；等待期间保持暂停，收到补充后重新检索。

```python
from langgraph.types import Command
from workflow import build_graph

state = start_conversation(feedback)
config = {"configurable": {"thread_id": state["thread_id"]}}
graph = build_graph(candidates, reviewer)
result = graph.invoke(state, config)
# 当 result 包含 __interrupt__ 时，展示其中的 questions 并收集答复。
result = graph.invoke(Command(resume={
    "answer": "The typed characters are invisible.",
    "updates": {"input_visible": False},
}), config)
```

默认使用 InMemorySaver，复用同一个 graph 和 thread_id 可在当前进程内继续会话；网页通过 checkpointer 参数接入 SqliteSaver，将检查点写入本地数据库。产生关联或新建建议后，图生成 handoff_draft 并结束本次执行，状态为 ready_for_review，供经办人确认。

关联编号通过现有 validate_action 核对本轮候选。unknown 演示保留 waiting_for_info；link、new 和 correction 演示生成 ready_for_review。循环测试可执行 `python -m unittest discover -s tests -p test_workflow.py -v`。

## Gemini 自然语言续答

`model_review.py` 共用首版的 Gemini 请求与结构化输出接口：

| 函数 | 结果 |
| --- | --- |
| extract_facts(state, questions, answer) | 返回模型版本和字段更新；明确更正采用新值，未知保留 null，症状与复现摘要使用英文支持检索 |
| review_dialogue(state) | 返回模型版本和 Decision；依据最新事实、逐轮答复、待确认字段、本轮候选及环境差异对照生成建议、证据和 1–2 个具体问题 |

问题编号由程序按轮次生成，引用地址由当前工单记录解析。每轮结构化输出限定 1 至 3 条证据，来源编号限定为原始反馈和本轮实际候选，返回后由程序复核。每份答复先提取字段，再记录来源轮次并重新检索。模型仅接收当前已提供的内容；开发卡片与参考结论留作人工核对。

追问与原因统一使用简短英文，支持中文答复。环境差异由程序逐候选列出，供模型核对；关联前应确认或解释影响判断的版本差异，并核对候选特有的复现条件。用户暂时无法检查的已问字段以 null 记录本轮来源。真实追问质量与关联时机通过在线记录验收。

`link_questions` 在模型提出关联后执行环境确认规则：候选已提供、当前缺失的环境字段，以及与候选不同且尚未经过用户确认的字段，转换为最多两个追问。用户确认或更正后继续检索和判断。关联需要触发操作、复现步骤或报错作为依据。环境字段已问过且仍无法确认时，缺少复现依据的会话会优先询问尚未问过的触发操作。已确认的跨版本差异继续交由模型评估。规则依据字段值及事实来源轮次执行，适用于任意候选编号。

`decision_questions` 统一检查关联和新建建议。已有候选时，新建建议先核对最相近候选涉及的环境信息，还需要具体触发条件、报错或答复中补充确认的复现步骤。具备可跟进的区别信息后，继续由模型判断候选是否匹配。空库中可跟进的反馈可直接形成新建建议。

```python
from model_review import extract_facts, review_dialogue

graph = build_graph(candidates, lambda state: review_dialogue(state)[1],
                    extractor=lambda state, questions, answer: extract_facts(state, questions, answer)[1])
result = graph.invoke(state, config)
result = graph.invoke(Command(resume={"answer": "The typed characters are invisible."}), config)
```

设置 `GEMINI_API_KEY` 后执行 `python dialogue.py 293585`。主案例可用以下人工模拟事实验收，逐次提供与实际问题相关的信息：

1. 集成终端里的输入字符不可见。
2. 更正受影响机器环境为 Windows x64 6.0.6001、VS Code 1.108.1；干净安装后打开终端并键入 dir，字符仍不可见，外部 Command Prompt 接受同样输入。

这些答复沿用开发场景的人工模拟设定。核对追问是否围绕剩余缺项、事实是否正确提取、补充后候选是否重排，以及充分证据后是否建议关联 #288707。真实动作以实际运行记录为准。

程序默认保存 `runs/dialogue-<thread_id>.json`，包含每轮完成状态、最终检查点、模型版本与每次调用耗时。`/quit` 保存后退出；模型失败时可输入 `y`，通过 `graph.invoke(None, config)` 重试检查点中的失败节点。提取失败保留已提交答复；判断失败保留已经更新的事实，重试继续本轮处理。进程内重试和未知答复由自动测试覆盖。

`runs/`、本地密钥文件和 Python 缓存由 Git 忽略。

## Streamlit 多轮页面

设置 `GEMINI_API_KEY` 后执行 `python -m streamlit run app.py`，选择 Gemini 并提交反馈。

1. 页面显示当前轮次、状态、候选、判断依据及具体追问；在 Your answer 输入自然语言答复，点击 Submit answer 继续。
2. Current details 展示最新事实，Conversation history 保留逐轮问题与答复。输入未知时继续等待，明确更正时按最新事实重新检索。
3. 形成关联或新建建议后，编辑 Handoff summary 并点击 Confirm handoff，保存经办人确认的摘要，状态更新为 completed。
4. Conversation 列出本地数据库中已提交的反馈；切换后保留各自进度和编辑草稿。
5. 请求失败时展示错误与已提交答复，Retry saved step 从检查点继续；Run offline rules 使用当前最新确认事实。

`conversation_ui.py` 管理页面会话与操作，复用 `workflow.build_graph`、`extract_facts` 和 `review_dialogue`。`conversation_store.py` 保存 SQLite 数据并重建图；`st.session_state` 保留当前浏览器的选择和已加载会话。模型在首次提交、补充提交或明确重试时调用。确认摘要通过 `graph.update_state` 更新状态。

页面自动测试使用模拟模型返回和真实 SQLite 文件，真实 Gemini 页面效果以本机人工验收为准。

人工验收：使用 #293585，先回答“字符不可见”，再按问题核对系统与 VS Code 版本，并补充本文件的人工模拟复现资料；核对候选与最新事实，编辑交接摘要并确认完成。另建会话回答暂时无法检查，核对保持等待；切回已完成会话，核对编辑内容与完成状态保留。

页面专项测试：`python -m unittest discover -s tests -p test_conversation_ui.py -v`。

## SQLite 会话恢复

`conversation_store.ConversationStore` 将两类内容保存到项目 `runs/conversations.sqlite`：

| 内容 | 保存方式 |
| --- | --- |
| 当前事实、来源、问答历史、轮次、候选、状态及待执行步骤 | LangGraph SqliteSaver 检查点 |
| 原始表单选择、模型名称、错误、已提交待处理答复、编辑草稿 | conversations 表中的 JSON |

页面启动时加载历史会话，通过原 thread_id 读取检查点。页面地址的 conversation 参数指定当前会话；首页默认显示最近创建的一条。同一本地数据库中的历史列表共用，各浏览器保留自己的当前选择；新提交的会话在其他浏览器刷新后可见。

已提交答复会在调用模型前保存。请求失败后重启应用，使用 Retry saved step 重试检查点中的步骤；提取失败沿用已提交答复，判断失败沿用已更新事实。查看历史、切换会话、恢复页面和确认交接均可直接读取本地内容。继续调用 Gemini 时设置启动终端的 GEMINI_API_KEY。

草稿编辑离开输入框时保存；确认后保存完成状态和最终摘要。数据库默认路径固定在项目 runs/ 下，可用 TRIAGE_DB_PATH 指定其他路径。迁移时停止应用并复制整个 runs/ 目录，再从同一数据库启动。命令行 dialogue.py 继续提供 JSON 导出，网页提供持久恢复入口。

人工验收：

1. 安装更新后的 requirements.txt，设置 GEMINI_API_KEY 后启动网页，选择 Gemini 提交 #293585。答复“字符不可见”，核对轮次、最新事实和历史。
2. 刷新当前页面，核对仍是同一会话、相同轮次和待回答问题；继续按问题提交答复。
3. 关闭页面，在终端按 Ctrl+C 停止应用。重新设置密钥并启动，进入 Conversation 选择原会话，核对历史和事实后继续答复。
4. 形成建议后编辑摘要，点击输入框外，刷新核对编辑内容；点击 Confirm handoff，重启核对 Completed 和最终摘要。
5. 另建一条会话并回答“暂时无法检查”。重启后核对仍在等待，切回已完成会话核对内容独立。

专项测试：`python -m unittest discover -s tests -p test_persistence.py -v`。覆盖刷新、重启、未知与更正、草稿与完成状态、三个模型失败阶段重试、独立数据库，以及两个独立 Python 进程间的检查点续答。
