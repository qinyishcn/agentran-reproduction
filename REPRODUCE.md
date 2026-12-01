# 运行说明

## 版本

| 项目 | 本次值 |
| --- | --- |
| 论文 | arXiv:2508.17778v2 |
| AgentRAN | `f770423fc821d1cc468ac924f66a8a4ca8d051a5` |
| OAI 子模块 | `ba020a18f672ab62c2050c73c91974c4fa5ac51d` |
| FlexRIC 子模块 | `6a595d8b243601b7148f60b5cb2cec47658e58c5` |
| 本机 | Windows、WSL2 `6.6.87.2-microsoft-standard-WSL2`、i5-13600K、RTX 3070 8 GiB、NVIDIA 驱动 `610.60` |
| Python | Windows 3.12.10，直接依赖见 `requirements.txt` |
| Docker | WSL Engine 29.1.3，Compose 2.40.3，InfluxDB 2.7.12 |
| 推理运行时 | llama.cpp b11516，CUDA 12，8192 上下文，单推理槽，温度 0，seed `20261201` |
| 权重 | `Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf`，量化仓库提交 `ae44f08e1392f39c0e474af10c3ff8355c8b6688` |
| 权重 SHA-256 | `2fde00ce69dd4899c70d020845e2638353015bba0fdf161b3eb965f2bca4464e` |

[论文](https://arxiv.org/abs/2508.17778v2) · [Qwen 模型](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507) · [使用的 GGUF](https://huggingface.co/bartowski/Qwen_Qwen3-4B-Instruct-2507-GGUF/blob/ae44f08e1392f39c0e474af10c3ff8355c8b6688/Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf) · [llama.cpp b11516](https://github.com/ggml-org/llama.cpp/releases/tag/b11516)

## 合成实验

在报告仓库根目录执行。将上游克隆放在报告目录外。

```bash
git clone https://github.com/wineslab/agentran.git ../agentran-upstream
git -C ../agentran-upstream checkout f770423fc821d1cc468ac924f66a8a4ca8d051a5
git -C ../agentran-upstream submodule update --init --recursive
git -C ../agentran-upstream apply "$PWD/scripts/fastmcp-compat.patch"

python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

在 Windows 可用 `.venv\Scripts\python.exe` 直接运行。初次试跑遇到两个兼容错误。MCP 2.3.0 已移除 `mcp.server.fastmcp`，切换为环境中已有的 `fastmcp.FastMCP`。切换后，协商成功但旧的启动 `ping` 返回 `Method not found`，通过列出工具验证服务就绪。补丁只调整导入和就绪检查。

用已校验的模型启动 OpenAI 兼容端点。若调用端在 Windows、推理在 WSL2，可将 `MODEL_URL` 设为 WSL 的 NAT IPv4，并让服务监听对应接口。若 Compose 容器也需要访问模型，监听 Docker bridge 可达的接口。

```bash
llama-server --model "$GGUF" --alias qwen3-4b-instruct-2507 --port 18791 \
  --ctx-size 8192 --n-gpu-layers 99 --parallel 1 --temp 0 --seed 20261201 --n-predict 512
export MODEL_URL=http://127.0.0.1:18791
```

上行实验读取实验 InfluxDB 的 `INFLUXDB_URL`、`INFLUXDB_TOKEN`、`INFLUXDB_ORG` 和 `INFLUXDB_BUCKET`。将其指向已初始化的本地实验实例。环路的合成 KPI 经函数参数传递，InfluxDB 用于记录意图和调度动作。Factory 脚本仅依赖模型 HTTP 端点和 Python 包。

```bash
python scripts/uplink.py ../agentran-upstream --llm-url "$MODEL_URL" --out reruns
python scripts/uplink.py ../agentran-upstream --llm-url "$MODEL_URL" \
  --feedback-guidance --intent-repeats 1 --out reruns/feedback-guidance
python scripts/factory.py --llm-url "$MODEL_URL" --out reruns
python scripts/factory.py --geometry alert-heavy --llm-url "$MODEL_URL" --out reruns/alert-heavy
python scripts/summarize.py --reruns reruns
```

以上命令生成 `reruns/`。验证本次归档统计时可直接执行 `python scripts/summarize.py`。同一随机种子用于确定场景，模型输出和执行耗时会随运行时及硬件变化。去掉 Factory 的 `--llm-url` 可以只跑冻结决策树和阈值对照。

## RFsim

本次首次原版构建在启用 E2 的 CMake 配置阶段没有找到 FlexRIC 的 `CMakeLists.txt`，容器内的 Git 子模块重试也失败。改用同一提交的软件构建，保留 Lua、telnet、InfluxDB 以及 RFsim，省去当前测量未用到的 USRP 和 FlexRIC 依赖。gNB 初次启动在 `pthread_create` 返回 `EAGAIN` 后退出。把实验容器的 `memlock` 设为 0 后，OAI 记录 `mlockall` 不允许，继而成功启动并完成传输。两项调整都局限于此次构建和实验容器。 [上游部署定义](https://github.com/wineslab/agentran/blob/f770423fc821d1cc468ac924f66a8a4ca8d051a5/deploy/docker-compose.yml)

以下在 Linux 或 WSL 的 Docker 宿主执行。叠加配置将 agent 指向宿主的 llama.cpp。连通后，`dl-traffic` 和调度 agent 会自动启动。采样脚本先保存动态控制阶段的 UTC 时间戳日志，再暂停 scheduler。固定限速对照在同一 UDP 流中采样，并保存 API 响应、gNB 和 iperf 日志。

```bash
export AGENTRAN_HOST_LLM_URL=http://10.71.0.1:18791
export INFLUXDB_TOKEN="$(openssl rand -hex 24)"
export INFLUXDB_PASSWORD="$(openssl rand -hex 20)"
bash scripts/build-rfsim-software.sh ../agentran-upstream
docker compose -f ../agentran-upstream/deploy/docker-compose.yml \
  -f scripts/rfsim.override.yml -f scripts/rfsim.software-images.yml \
  up -d --build dl-traffic scheduler-agent
bash scripts/rfsim-samples.sh reruns/rfsim
python scripts/summarize_rfsim.py reruns/rfsim --figure reruns/rfsim.png
```

`python scripts/summarize_rfsim.py` 可直接核对本次归档。初次固定 1 Mbit/s 后另建 iperf 连接时 TCP 握手超时，因此正式对照用 100 Mbit/s 配置建立一个反向流，然后在该流内切换限速。
