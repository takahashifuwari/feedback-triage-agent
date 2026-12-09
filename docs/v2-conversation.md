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

这些场景属于开发集，第七天的新验收集应按关联目标或故障场景分组隔离，不复用本组的题目和答复。已有单轮冻结评估集保持不变。

## 核心函数

| 函数 | 输入与结果 |
| --- | --- |
| start_conversation(feedback, thread_id=None) | 保存原始反馈，初始化当前事实与第 0 轮来源记录，创建独立会话 ID |
| record_answer(state, questions, answer, updates) | 接收问题、答复原文和结构化更新，增加一轮记录，更新待确认项，进入 reviewing 并清空上一轮候选、建议与交接草稿 |
| build_query(state) | 按最新事实构建 Feedback 格式的检索输入，保留原始编号、链接与首次提交时间 |

`updates` 是已经提取并确认的字段映射，例如 `{"input_visible": False, "shell": "PowerShell"}`。症状更正应同步提供新的 `symptom_summary`。自然语言事实提取将在 Gemini 接入阶段实现。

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

`workflow.build_graph(candidates, reviewer, checkpointer=None)` 编译四个节点：search 检索、decide 判断、await_answer 等待答复、handoff 生成交接摘要。reviewer 接收当前 ConversationState，返回 Decision；模型接入使用同一接口。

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

默认使用 InMemorySaver，复用同一个 graph 和 thread_id 可在当前进程内继续会话；后续通过 checkpointer 参数接入 SQLite。产生关联或新建建议后，图生成 handoff_draft 并结束本次执行，状态为 ready_for_review，供经办人确认。

关联编号通过现有 validate_action 核对本轮候选。unknown 演示保留 waiting_for_info；link、new 和 correction 演示生成 ready_for_review。循环测试可执行 `python -m unittest discover -s tests -p test_workflow.py -v`。
