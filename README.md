# AgentRAN 实验复现报告

2026 年 12 月 1 日 · arXiv:2508.17778v2 · 本地软件实验

本次跑通了公开版 OAI RFsim 单 UE 下行闭环，并用本地软件复做论文的上行协调和干扰重训练实验。三 UE 上行模型中，紧急阶段 MTC 平均 **27.13 Mbit/s**，只有 **6.3%** 的采样达到 30 Mbit/s。干扰预测在一组合成轨迹上由 **61.85%** 恢复到 **92.02%**，简单阈值触发器取得相同结果。论文的空口吞吐量、YoctoWatt 功耗和 Propsim 三个准确率仍需原平台或原始数据验证。 [论文 §IV](https://arxiv.org/html/2508.17778v2#S4)

## 论文与公开实现的对应关系

| 论文项目 | 论文环境和结果 | 本地验证范围 |
| --- | --- | --- |
| 表 I、图 2，上行协调 | X5G 的 OAI/Aerial、A100、Foxconn RU、3 台商业 UE、Redis、Claude Sonnet 4。两个 FWA 与一个 MTC。紧急期间 MTC 达 30–40 Mbit/s，应急解除后实测功耗少约 200 mW。 | 公开 L2、调度、MCP 代码接入三 UE 上行模型。自行补充功控策略。采集吞吐量和目标 SNR。 |
| 图 3，AI-RAN Factory | Propsim 自由空间路径损耗、X410 四通道、100 ms 预测步长与 1 s 预测范围。论文报告准确率 97% → 43% → 95%。 | 自由空间路径损耗生成独立轨迹，决策树、本地 LLM 触发器、阈值对照和部署门槛。 |
| 公开仓库的 RFsim 示例 | 一个 RFsim UE，下行 UDP，InfluxDB 遥测，L2 Manager 生成子意图，调度 agent 更新业务类吞吐量上限。示例默认在 1 和 3 Mbit/s 之间切换。 | 在本机完成 UE 入网、InfluxDB 遥测、调度 agent 下发、Lua 应用和接收吞吐测量。 |

公开版的功控和 PRB agent 均为模板，`make_decision()` 未实现。检查了 AgentRAN 的 `main`、`release` 和发布页，以及所固定的 OAI 子模块。本次查到的公开文件没有论文 Redis 原始时序、Propsim/X410 告警轨迹或 Factory 训练脚本。仓库发布历史始于 2026 年 5 月，晚于 arXiv v2。 [AgentRAN 固定版本](https://github.com/wineslab/agentran/tree/f770423fc821d1cc468ac924f66a8a4ca8d051a5) · [功控模板](https://github.com/wineslab/agentran/blob/f770423fc821d1cc468ac924f66a8a4ca8d051a5/agents/power_agent.py) · [PRB 模板](https://github.com/wineslab/agentran/blob/f770423fc821d1cc468ac924f66a8a4ca8d051a5/agents/prb_agent.py) · [OAI 固定版本](https://github.com/wineslab/oai-release-agentRAN/tree/ba020a18f672ab62c2050c73c91974c4fa5ac51d)

## 实验 1 · 上行意图与控制

原版 L2 和调度 agent 通过本地 Qwen3-4B-Instruct-2507 生成结构化动作。MCP 服务通过 HTTP 把动作发给本地上行模型，另用 InfluxDB 接收 agent 意图和调度日志。模型包含两个饱和 FWA UE 和一个饱和 MTC UE。每秒根据目标 SNR、同种子独立高斯扰动和修正的 Shannon 速率计算可用速率。模型使用 25 MHz 等效带宽、65% 利用系数和 3 dB 实现损耗。每个 UE 等份分配空口时间，用不满份额的 UE 将剩余时间让给其他 UE。论文采用 OAI 变体的比例公平调度及实际 UL TPC。

每 30 个模拟秒做一次控制决策，输入为最近 10 个一秒采样。时间 300 s 和 600 s 切换意图。吞吐量上限 3–100 Mbit/s。SNR 单次调整最多 3 dB。因公开 MCP 下限为 −2 dB，使用区间 [−2, 18] dB。固定对照始终使用相同初始条件 100 Mbit/s 上限和 15 dB SNR，且和 agent 运行共享相同的信道扰动。

| 策略 | 阶段 | FWA 平均每 UE (Mbit/s) | MTC 平均 (Mbit/s) | MTC 目标 SNR 均值 (dB) | MTC 达标采样占比 |
| --- | --- | ---: | ---: | ---: | ---: |
| 固定控制 | 正常 | 22.09 | 22.22 | 15.0 | — |
| 固定控制 | 紧急 | 22.15 | 21.97 | 15.0 | 0.0% |
| 固定控制 | 解除 | 22.11 | 21.95 | 15.0 | 100.0% |
| AgentRAN | 正常 | 27.25 | 27.38 | 18.0 | — |
| AgentRAN | 紧急 | 27.31 | 27.13 | 18.0 | 6.3% |
| AgentRAN | 解除 | 30.72 | 4.09 | 4.5 | 46.3% |

每阶段 300 个一秒采样。紧急和解除阶段分别按 30 和 5 Mbit/s 计算达标采样比例。固定对照在解除阶段仍维持高吞吐量和高 SNR，因此达标率只反映吞吐量，不反映节电目标。无线模型没有功耗计量。

L2 三种意图各请求 10 次，结构化子意图 30/30 可解析。这些重复调用使用同一模型和零温度。闭环中的调度和功控响应各 30/30 可解析，10 条动作经 MCP 与 HTTP 到达代理模型。最大的目标 SNR 单步变更为 3 dB。

紧急子意图传达了 MTC 每设备至少 30 Mbit/s，但同时要求保持 FWA 表现。调度 agent 整段维持两个业务类限速 100 Mbit/s，未从 FWA 释放空口时间。应急解除后，调度 agent 将 MTC 上限设为 5 Mbit/s，功控 agent 连续六次每次降低 3 dB，最终降到 0 dB。该阶段的功控子意图遗漏了 MTC 的 5 Mbit/s 需求，部分采样随后低于该目标。 [闭环时序](results/uplink_timeseries.csv) · [全部子意图、请求和动作](results/uplink_decisions.json)

![上行模型的吞吐量、限速和目标 SNR](figures/uplink.png)

补充运行将运营者原意传给两个下级 agent，并提示它们用最近的吞吐量检查最低需求。解除阶段 MTC 平均 4.88 Mbit/s，达标采样占比从 46.3% 升至 78.7%，目标 SNR 均值为 6.0 dB。紧急阶段的达标率仍为 6.3%，因为模型给出的 FWA 上限仍高于该业务实际吞吐。这个变体仅跑了一条闭环轨迹。 [反馈引导时序](results/feedback-guidance/uplink_timeseries.csv) · [决策](results/feedback-guidance/uplink_decisions.json) · [图](figures/uplink_guided.png)

在同一组合成信道下，手工将两个 FWA 的限速降到 20 Mbit/s、MTC 保持 100 Mbit/s 上限并保持 18 dB SNR，MTC 平均可达 41.49 Mbit/s，300 个采样均满足 30 Mbit/s。这表明该模型内存在可行的 FWA 限速，实际 agent 在该轮没有找到它。 [可行性对照](results/summary.json)

## 实验 2 · 干扰预测与重训练

合成模型采用 3.55 GHz 自由空间路径损耗、17 dBm 等效发射功率、0.8 dB 测量扰动和独立轨迹偏移。监测器只接收 A/B/C 当期信号和 D/E 二值告警，以 100 ms 为步长预测接下来 10 个采样内是否有任一 D/E 信号超过 −70 dBm。位置和功率是本次建模选择。每种几何做 10 个种子，每条路线每种子 1,300 个留出样本。不同轨迹用于初始训练、漂移监测、新数据训练、部署验证和最终测试，连续采样存在相关性。最终测试不用于触发或部署。

对照包含冻结的初始树，以及监测窗口准确率比已知路线参考下降至少 15 个百分点后才请求重训练的阈值触发器。LLM 读取参考与当前窗口的统计和混淆计数，自行决定是否请求重训练。两个触发器使用相同的树与验证门槛。候选树合并原轨迹和新轨迹训练，须在验证集上将新路线准确率提高至少 5 个百分点，且已知路线准确率下降不超过 5 个百分点。

| 路线 | 冻结树准确率 | LLM 触发后准确率 | 冻结树 → LLM 召回率 | 冻结树 → LLM 假阳性率 |
| --- | ---: | ---: | ---: | ---: |
| 已知 | 90.03% | 90.04% | 92.08% → 92.21% | 12.54% → 12.71% |
| 西向新路线 | 61.85% | 92.02% | 56.39% → 94.69% | 14.16% → 19.58% |

西向准确率的跨种子样本标准差从 37.54 个百分点降到 1.80 个百分点。阈值策略与 LLM 在同样的 4/10 种子部署更新树，最终预测结果一致。LLM 在已知路线请求重训练 8/10 次，在西向路线请求 10/10 次。阈值策略分别为 0/10 和 4/10 次。此处优势来自将新场景纳入训练与验证，未观察到 LLM 触发器带来额外的准确率增益。 [逐种子混淆计数](results/factory_metrics.csv) · [触发与部署记录](results/factory_decisions.json)

![决策树在留出合成轨迹上的准确率与召回率，误差线为跨种子标准差](figures/factory.png)

敏感性检查使用另一组邻区位置和西向路线，西向样本的告警率为 98.2%。冻结树准确率达 97.85%，但假阳性率也达 88.25%。始终预测有告警在这组数据上的准确率为 98.2%，假阳性率为 100%。LLM 在 5/10 条西向监测轨迹上请求重训练，验证门槛没有放行任何更新。本地对照量化了告警预测质量，PRB 屏蔽后的真实干扰和吞吐量仍需联动验证。 [逐种子结果](results/alert-heavy/factory_metrics.csv) · [触发记录](results/alert-heavy/factory_decisions.json)

## 公开版 OAI RFsim · 实际下行闭环

`OAI 5G Core → gNB → nrUE` 完成注册和 PDU 会话。下行 Lua 调度器上报 KPM，经 InfluxDB 进入调度 agent。Qwen 根据 L2 子意图生成限速决策，MCP 经 HTTP 和 OAI telnet 将限速写入运行中的 Lua 调度器。gNB 日志记录初始配置 3 Mbit/s，随后 **17 次**在 1 与 3 Mbit/s 间交替生效，相邻变更间隔中位数 **2.38 s**。这一段 43 个一秒接收样本平均 **6.45 Mbit/s**，包含启动阶段。 [L2 子意图](results/rfsim/l2-subintents.json) · [Agent 输出](results/rfsim/agent-actions.log) · [gNB 生效记录](results/rfsim/gnb-application.log) · [接收端记录](results/rfsim/agent-traffic.log)

暂停调度 agent，用同一个反向 UDP 流保持 10 Mbit/s 输入负载。对两个业务类同时设置相同限速，按 1、3、3、1、1、3 Mbit/s 顺序测试。每段去掉控制响应后的前 2 s，统计覆盖后续窗口内的 7 个完整一秒区间。

| 配置的下行限速 | 各次接收均值 (Mbit/s) | 三次平均接收吞吐量 |
| --- | --- | ---: |
| 1 Mbit/s | 3.70、3.48、3.67 | 3.61 Mbit/s |
| 3 Mbit/s | 9.24、9.39、9.37 | 9.33 Mbit/s |

限速变更确实影响了接收吞吐量，但实测速率高于配置值，甚至在固定动作窗口也有偏差。Lua 的令牌桶按估算的每 PRB 字节数扣减预算，限速参数不能作为接收端速率。此处保留端到端实测偏差，具体超限来源未单独归因。 [固定动作](results/rfsim/fixed-gnb.log) · [接收端记录](results/rfsim/fixed-traffic.log) · [统计](results/rfsim/summary.json) · [OAI 下行 Lua 调度器](https://github.com/wineslab/oai-release-agentRAN/blob/ba020a18f672ab62c2050c73c91974c4fa5ac51d/pf_dl_pipe_logger.lua)

![固定限速与实际 RFsim 下行接收速率](figures/rfsim.png)

## 复跑

报告附带复跑脚本、依赖版本、MCP 兼容补丁、模型校验值和实验记录。两个统计脚本从 CSV、JSON 和日志重新生成汇总，并校验动作边界、记录数与混淆矩阵。 [运行说明](REPRODUCE.md) · [合成实验统计](results/summary.json) · [RFsim 统计](results/rfsim/summary.json)
