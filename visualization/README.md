# PawBench Results Viewer

一个零额外运行时依赖的本地只读 Viewer，用于浏览 PawBench `results/`：

- run 汇总、score 分布和 label 切片
- Board 模型规模—得分图：合并 published submissions 与本地 results，可切换 Overall/L1/L2/L3 并按 harness/source 筛选
- Board 本地 run 效率图：每个 run 显示 Overall 主点，并以浅色 L1/L2/L3 点补充难度切片；横轴从高到低展示平均 tokens/task，纵轴展示 score
- score 使用连续红黄绿映射：0.1 以下为红色，0.9 以上为绿色，中间连续渐变
- 任务搜索、筛选、排序和评分详情
- trial 首屏将 complexity 与 capabilities 分开显示；Task / Trajectory / Metadata / Verifier 标签页分别承载数据集题目、执行步骤、运行元信息与实际评分
- Task 标签页以安全的轻量 Markdown 样式渲染 Prompt、Expected Behavior、评分标准/代码和备注；Automated Checks 默认折叠，并列出该任务存在的 assets
- Trajectory 按 user/assistant 回合展示，user 与 reasoning 使用轻量 Markdown 渲染，reasoning 默认展开；tool call 与 tool result 收进对应 assistant step，参数和长输出默认折叠
- 多个模型或 run 的 task-level 对比
- 每 10 分钟自动检查 checkpoint 变化，也可随时手动刷新

## 启动

从仓库根目录运行：

```bash
./visualization/run_viewer.sh
```

默认地址为 <http://127.0.0.1:8080>，默认读取仓库内的 `results/`、`submissions/` 和 `data/pawbench-v1.0/`。

可选参数：

```bash
./visualization/run_viewer.sh \
  --results-dir /path/to/results \
  --data-dir /path/to/data/pawbench-v1.0 \
  --submissions-dir /path/to/submissions \
  --host 127.0.0.1 \
  --port 8080
```

也可以通过 `PYTHON_BIN=/path/to/python` 指定 Python。要求 Python 3.11+，不需要安装第三方包或执行前端构建。

## 结果目录识别

服务递归寻找具备以下顶层字段的 JSON 文件：

```text
benchmark: string
summary: object
results: array
```

标准 PawBench 路径可以直接识别：

```text
results/<run>/pawbench/<model>/<harness>/<checkpoint>.json
results/<run>/pawbench/<model>/<harness>/transcripts/<task_id>.jsonl
```

当 `runs_per_task > 1` 时，transcript 使用 `<task_id>_runN.jsonl`。Transcript 和数据集 task 定义仅在打开 trial 时加载，大文件不会拖慢 run 列表。

默认数据集目录为仓库内的 `data/pawbench-v1.0`，任务目录是 Viewer 的规范任务索引。文件名按下面的结构拆分：

```text
T013_claweval_M099_su7_price_from_image_zh.md
└T013  └claweval └M099_su7_price_from_image_zh
 PawBench ID  source benchmark  source name
```

匹配时会统一使用 PawBench ID、文件名中的 source name 和 front-matter `id` 三个候选键。结果与 transcript 对齐后，页面及跨 run 比较使用稳定的 PawBench ID；原始 result/transcript key 仍会在 Metadata 中显示。没有对应定义或 assets 的任务会明确显示 unavailable/空状态，不影响其他结果浏览。

Difficulty 和 Capabilities 不使用结果 JSON 中预先汇总的 `summary.by_label`。Viewer 会先按规范 PawBench ID 找到 task 定义中的 Complexity/Capabilities，再读取对应 result score 重新聚合。多次运行同一任务时先计算该任务的 trial 均值，因此分类中的 `tasks` 数量是唯一任务数，不会被重复 trial 放大。

## Board 数据口径

Board 页面读取 `submissions/` 中的 `overall` 与 `by_complexity`，并与最新的本地 model/harness run 合并展示。同一来源、model、harness 存在多个文件时选择更新时间最新的一个；submission 与 local 不会互相覆盖。

本地 Board 分数不使用 checkpoint 的汇总 score。Viewer 先通过 task catalog 对齐 canonical PawBench ID，同一 task 的多次 trial 先求均值，再对唯一 task 计算 Overall 与 L1/L2/L3。未完成的 run 仍会以空心虚线点展示，并明确标注已完成任务数。

横轴在 40B 处断开：左侧为 0.5B–40B 的 log2 轴，右侧是紧凑的大模型/MoE 相对尺度。模型规模来自 `visualization/model_metadata.json`；`estimated`/`inferred` 只用于相对位置，tooltip 会明确显示口径。未登记模型进入 `Unknown / API` 区域，不会被忽略。

第二张图只读取每个 model/harness 最新的 local run。每个 run 先按 canonical task 聚合 trial，再对 task 求平均 score 和平均 tokens/task，因此当前三个 local run 产生三个醒目的 Overall 点；L1/L2/L3 使用各自任务集合计算并以浅色点显示在同一张图。横轴范围由这些聚合点决定并从最大值向最小值递减；缺少 total 时使用 prompt 与 completion token 之和。点击任一点会打开对应 run。

两张 local run 图复用 Board 顶部的 harness/source 筛选与 harness 配色：OpenClaw 用圆形、Hermes 用菱形、QwenPaw 用三角形。Overall 是实心主点；L1/L2/L3 是同色空心小点，分别使用实线、虚线、点线边框。默认不绘制连线以避免视觉噪声；悬停或聚焦某一点时才显示该 run 的难度关系线。每个模型名称在一张图中只显示一次。

为避免不完整 run 干扰趋势，local token 与 turns 图只显示 `tasks_completed > 80` 的 run；Overall score 图不使用此门槛。

第三张图使用相同的 run 与难度聚合方式，但横轴改为平均 assistant turns/task。Viewer 只计数 transcript JSONL 中 `type: message` 且 `message.role: assistant` 的事件；不会把 user 或 tool result 计入 turns。缺失或损坏 transcript 的 trial 会被排除并提示。

损坏的候选 checkpoint 会在首页显示警告，但不会阻止其他 run 被浏览。损坏的 JSONL 行会单独报告，其余合法事件仍会显示。

## 只读与安全边界

- 服务只实现 `GET` 和 `HEAD`，不提供修改、上传或删除 API。
- 原始 `results/` 与 `submissions/` 不会被转换、复制或写入。
- 浏览器只能使用服务端生成的 opaque run/trial ID，不能提交任意文件路径。
- transcript 路径会在服务端验证，symlink 或路径穿越不能逃出所选 `transcripts/` 目录。
- task 与 asset 同样只通过服务端索引和 opaque ID 访问；asset 必须仍位于配置的数据集 `assets/` 根目录。
- 页面使用 DOM `textContent` 渲染任务和 transcript 内容，不执行其中可能出现的 HTML 或脚本。
- 默认仅绑定 `127.0.0.1`；只有显式设置其他 `--host` 时才会对外监听。

Viewer 不读取结果目录中的 `workspaces/`、Docker image 或其他评测产物目录；数据集侧只读取 `tasks/` 与任务引用的 `assets/`。
