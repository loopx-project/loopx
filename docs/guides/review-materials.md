# 审阅工作成果 / Review work materials

材料准备好后，工作台的 **待验收成果** 从完整 canonical User Todo 来源统计尚待处理的
材料数量，并显示有界标题；这不受通用 Todo 列表的三条摘要限制。点击一项，直接进入
该 Goal 的 **成果** 页，打开对应版本；材料多于首页标题数时，**查看全部** 进入同一 Goal
的完整材料目录。

在目录的 **材料标题或 Agent** 中输入关键词并选择 **查找**，可以查找尚未加载到
页面上的旧材料。搜索匹配标题、创建 Agent 或负责 Agent，不搜索报告正文；忽略大小写，
按字面文本匹配，不需要正则表达式。结果数量是匹配的材料总数，**更多材料** 继续读取
同一次查找的后续页。没有匹配时，可以更换关键词或 **清除** 恢复完整目录。

打开材料仍读取所选的确切版本；返回目录保留查找条件。搜索和阅读都不会验收材料、
发送反馈或启动 Agent。若来源不可读，请按页面提示恢复来源后刷新，不把错误当作零条结果。

![查找目录中较早的材料 / Search older catalog materials](assets/review-materials/catalog-search.png)

窄屏也保留查找、清除和准确版本入口。
Search, Clear and exact-edition reading remain available on narrow screens.

![窄屏材料查找 / Narrow-screen material search](assets/review-materials/catalog-search-narrow.png)

![工作台中独立的待验收成果入口](assets/review-materials/home.png)

在阅读区选择 **页面版** 或 **文字版**。**提出反馈** 会打开负责 Agent 的工作对话，
带上原请求和 Todo 引用；撰写反馈不会自动发送。**验收这份材料** 使用现有操作预览，
确认后处理这一个版本的 User Todo。
阅读、刷新、切换格式都不会处理验收。修订版独立提醒，旧版本的处理结果保留。
页面版提供静态目录；打开外部来源链接请切换到文字版。

![在成果页阅读、验收和反馈](assets/review-materials/reader.png)

窄屏保留正文与操作。报告日期、条目计数和来源回执在报告附录中展开。

![窄屏阅读与反馈入口](assets/review-materials/reader-narrow.png)

**来源与版本** 可展开查看生成记录和摘要。若原材料不可读，页面显示错误及刷新入口；
原提醒继续保留，不会因为读取失败而变成已验收。

## 定时准备材料

在 Goal 设置中打开定期报告配置，选择 `weekly-progress` 和日历，开启
**材料就绪后请求验收**。接收会话可选本 Goal 已有的受管原会话，或 **已授权的 LoopX 管家**。
预览并保存前，可以在设置里查看管家私聊对本 Goal 的授权状态。定时审阅默认关闭。

例如希望上午 9 点前审阅，可以把日历触发时间设为每天 08:30，时区设为 `Asia/Shanghai`，
给生成和核验预留时间。到期后由现有唤醒机制开始准备。送达使用届时有效的会话授权，
以实际投递回执确认。暂时无法投递时保留该期材料，恢复授权后可继续处理该期。
关闭订阅会停止后续自动处理，已有待审阅版本仍可阅读和处理。

Agent 也可以为已经生成的配对报告显式请求审阅：

```bash
loopx periodic-report request-review \
  --goal-id <goal-id> --agent-id <registered-agent> \
  --bundle-json <generation-bundle.json> --execute
```

省略 `--execute` 仅验证请求。命令接受同一报告的内置 Markdown 和 HTML 生成包；
它不会调用模型、启动实验或授权后续工作。相同 Goal、生产者和生成包重试不会重复提醒，
也不会重新打开已处理版本。

原会话已知时可加 `--session-id <original-session-id>`。选择原会话的日历报告会自动绑定
该会话。使用管家的材料可以向已授权的私聊提交对应版本的反馈；管家不可用时，可从
负责 Agent 的会话目录选择会话并填写反馈草稿。

## English

**Results awaiting review** on Home counts pending materials from the full
canonical User Todo source and shows bounded titles, independently of the
generic three-item Todo summary. Select a title to open its exact edition in the
Goal's **Results** tab. When more materials exist than the shown titles,
**View all** opens that Goal's complete material directory. Page and text views
are available. **Give feedback** prepares a draft in the responsible Agent's work
conversation; it does not send it. **Accept this material** uses the existing
action preview and handles only that edition's User Todo, not Goal acceptance.
Reading and refreshing never acknowledge a result. Revised editions have
independent review decisions. Unreadable material retains its pending request.

In the catalog, enter a keyword in **Material title or Agent** and choose
**Search** to find older materials even before their pages have loaded. Search
matches titles, creating Agents and responsible Agents, not report bodies. It
is case-insensitive literal text, not a regular expression. The count covers
all matching materials; **More materials** continues the same search. Change
the keyword or **Clear** to recover from an empty result.

Opening a result still reads that exact edition. Returning to the catalog
preserves the search. Searching and reading do not accept materials, send
feedback or start an Agent. If the source is unavailable, recover it as directed
and refresh; an error is not an empty result.

In Goal settings, configure the `weekly-progress` report and calendar, then
enable **Request review when ready**. For the destination, choose an existing
managed conversation in the Goal or **Authorized LoopX Steward**. Check the
private Steward's authorization in settings before previewing and saving.
Scheduled review defaults off.

For a 09:00 review, an 08:30 `Asia/Shanghai` calendar can reserve preparation
time. The existing wake mechanism starts the preparation when due. Delivery
requires a current conversation grant and is confirmed by the delivery receipt.
If delivery is temporarily unavailable, the edition remains available for retry
after access is restored. Turning off the subscription preserves earlier editions.

The explicit CLI above queues an existing built-in report bundle without a
model call. Retry identity includes Goal, producer and exact bundle; retries do
not duplicate requests or reopen handled editions.

Use optional `--session-id <original-session-id>` to retain an exact feedback
destination. Calendar reports set to use the original conversation bind it
automatically. For Steward reviews, feedback can be sent to the authorized private
conversation for that edition. If the Steward is unavailable, choose a conversation
from the responsible Agent's directory and prepare a feedback draft.

## Rendering boundary

The embedded reader displays the built-in report in a scriptless, opaque
sandbox with a restrictive content policy. Host review controls sit outside
that frame. The embedded layout removes the repeated title and standalone
script-driven controls while retaining report summaries, periods and sources;
the exact Markdown remains available. Reporting-window and fallback count metadata
remain in the report appendix so the first viewport can show the judgment.
Report bytes cannot execute host actions.
In-document anchors stay in the report; external source links are available in
text view. The anchor handling follows the
[documented srcdoc URL behavior](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/iframe#srcdoc).
Canonical User Todos own review state; the report file and reading preferences
are not a second authority store.

This boundary takes inspiration from
[Porthole](https://github.com/botiverse/porthole) and its
[threat model](https://github.com/botiverse/porthole/blob/main/docs/THREAT_MODEL.md).
It adds no Porthole dependency, arbitrary HTML app runtime, host-function bridge
or annotation service.
