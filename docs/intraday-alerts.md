# GPT_Flow 盘中提醒

工作流 intraday.yml 在周一至周五北京时间 09:15 请求启动，11:30 至 13:00 暂停，15:00 最后检查。GitHub 调度可能延迟。集合竞价期间检查行情，连续竞价后判断信号。日期或时间不匹配时不发提醒。

使用仓库原有 INTRADAY_HOLDINGS、DINGTALK_WEBHOOK_URL、可选 DINGTALK_SECRET、EMAIL_SENDER、EMAIL_PASSWORD 和 EMAIL_RECEIVERS。不在运行日志输出名单、消息或令牌。手动 verify 只检查行情，不发送消息。monitor 在当日盘中运行，默认 5 分钟，也可选 1 或 15 分钟。手动周期不改变次日定时任务。

目标每 15 秒轮询一次。用腾讯分时历史预热 MACD（12、26、9），至少 35 根已完成 K 线。DIF 上穿 DEA 提醒金叉，下穿提醒死叉。收盘价突破前 10 根最高或最低收盘价且成交量比对应极值柱少至少 30% 时提示量价背离。下跌且量达前 10 根均量 1.5 倍提示放量风险。量为累计成交量差值。保留原均价偏离反转提醒。同根技术信号合并，邮件和钉钉分别去重，重启后记录重置。仅作行情提醒，不自动交易。

在插件「盘中信号 → 推送名单」管理仓库 Actions 变量 INTRADAY_SELECTION。未设置时沿用原持仓。inherit 模式从原持仓加入、排除指定股票，only 模式只使用指定股票。排除优先，空的 only 名单不推送。变量格式见 .env.example。名单只包含六位股票代码，具有仓库变量读取权限的用户可见。正在运行的任务保留启动时名单，需停止并重新启动才能立即使用新名单。
分时数据缺少成交额时，用每分钟成交量与分钟价格加权估算均价，并标注估算。

## 微信推送

在 WxPusher App「我的 → 推送渠道」绑定并启用微信 ClawBot，使用同一账号[获取个人 SPT](https://wxpusher.zjiecode.com/docs/#/?id=spt)。在 GitHub 仓库 Settings → Secrets and variables → Actions 的 Secrets 中新增 WXPUSHER_SPT。不要写入普通变量、代码或工作流输入。

在 GPT_Flow「盘中信号 → 微信推送」中点击「仅测试微信」，或手动运行 intraday.yml 选择 wx-test。该测试不发邮件或钉钉，不读取持仓。成功表示 WxPusher 已受理，需在微信确认收件。监控从下一次启动开始使用该密钥，向 WxPusher 发送触发股票的名称、代码、时间、价格和原因。删除该密钥可停用微信推送，其他渠道不受影响。
