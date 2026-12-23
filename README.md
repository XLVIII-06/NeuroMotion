# NeuroMotion

NeuroMotion 用于同步记录和分析电刺激、后肢运动与肌电（EMG）。它从视频中追踪五个反光点，通过 LED 与刺激记录中的共同 TTL 信号对齐时间，把每次刺激及其前后的运动轨迹组织成可回看、可导出的 Trial。

**已有动捕视频和 BL-422I 数据时，无需连接 MCU、相机或 ADS 模块。** 安装客户端后，直接从[数据预处理](#数据预处理)开始。需要自行录制时，按实验选择相机、同步信号和 EMG 采集硬件。

## 功能与入口

| 要完成的工作 | 客户端入口 | 主要结果 |
| --- | --- | --- |
| 批量处理实验数据 | 数据预处理 | 匹配视频、刺激 CSV 和参数表，追踪五点，校正时间，生成分层数据集 |
| 检查刺激前后的运动 | 数据集回看 | 同步显示视频、关节点、髂嵴参考棍状图、刺激参数和 TTL 状态 |
| 修正误识别或漏检 | 数据集回看 → 点位复核 | 逐帧确认、重标、标记缺失或撤销，导出修正后的 Trial |
| 录制 DECXIN 视频 | 相机录制 | 可配置分辨率、帧率、曝光、增益和首尾缓冲，保存 AVI 与逐帧日志 |
| 采集双通道或四通道 EMG | 设置 → 启用实时采集 | 实时预览、滤波、TTL 和丢样统计，保存原始串口数据及 CSV |

视频与刺激的批处理流程可以独立运行。实时 EMG 另存为采集会话，下面介绍的 Block 时间表主要包含运动和刺激数据。

## 安装与启动

### Windows 客户端

在 [GitHub Releases](https://github.com/XLVIII-06/NeuroMotion/releases) 查看已发布版本。使用预编译目录包时，完整解压到可写目录，双击 `NeuroMotion.exe`。移动软件时请一起复制以下三项，无需另外安装 Python。

```text
NeuroMotion.exe
NeuroMotion.pkg
NeuroMotion.runtime/
```

Git 仓库提供源码。需要使用 main 分支的最新功能时，可直接从源码运行，或在本机打包。

### 从源码运行

以下命令使用 Windows PowerShell 和 64 位 Python 3.13。请安装带 Tkinter 的 Python。已克隆仓库时，从仓库根目录执行第三行及后续命令。

```powershell
git clone https://github.com/XLVIII-06/NeuroMotion.git
Set-Location NeuroMotion
Set-Location NeuroMotion_GUI
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py gui
```

如需打包，先退出客户端，在 `NeuroMotion_GUI` 目录运行以下命令。构建脚本在双通道和四通道模拟自检通过后备份旧版，并将新程序安装到当前目录。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe scripts/build_windows.py
```

**仅使用 DECXIN 录制功能时需要额外准备相机 SDK。** 将 Nori Xvision 10.00.10 的 `Libraries/win64/Nori_Xvision_API_x64.dll` 放入 `NeuroMotion_GUI/neuromotion/camera/`，再启动或构建。厂商 DLL 不随源码分发。录制还需要支持 `VIDEOWRITER_PROP_RAW_VIDEO` 的 OpenCV FFmpeg 后端。离线处理已有 MP4、AVI 时，只需当前环境能够解码视频。

## 数据预处理

### 1. 整理输入文件

建议每个 Session 使用独立目录，每个 Block 放一对同名视频和 BL-422I 导出文件。以下示例中，B01 和 B02 属于同一动物的同一次实验。

```text
20261214/
├── Subject20261214#1_Session20261214.csv
├── 2026-12-14_B01.avi
├── 2026-12-14_B01.csv
├── 2026-12-14_B02.mp4
└── 2026-12-14_B02.csv
```

- **视频**应拍到五个反光点、LED 起始编码和后续方波。同一 Block 只保留一个同名视频。需要毫米坐标时，还应有棋盘格位于运动平面的清晰画面。
- **刺激 CSV** 使用 BL-422I 第二通道中的 TTL 波形和事件列中的刺激标记。视频 LED 与 BL-422I 必须记录同一同步源。
- **参数表**按 `Subject<动物编号>_Session<会话编号>.csv` 命名。Block 可写作 `B02` 或 `2026-12-14_B02`。波宽和波间隔按列名读取。幅度 `0~-3/-0.1` 表示从 0 到 −3 mA，每步 −0.1 mA，频率扫描采用相同写法。

程序按刺激串划分 Trial。例如 `Stimulate: -1.50mA, 190.5Hz, 10c` 与后续 9 个脉冲标记组成一个 Trial。单脉冲各自形成一个 Trial。设备记录与参数表不符时，请核对原始记录，保留差异原因。

### 2. 标注与运行

1. 打开“数据预处理”，选择实验目录，检查配对并勾选要处理的 Block。输出目录应放在原始实验目录之外。
2. 在首帧依次点击**髂嵴、大转子、膝外侧、外踝、趾部**的反光球中心。切换到“框选 LED”，拖出发光区域，尽量避开其他亮点。保存标注设置，便于复用。
3. 需要毫米坐标时，加载与镜头、焦距和分辨率匹配的内参 JSON，或用多角度棋盘格视频计算内参。再指定运动平面的棋盘格帧。单独完成内参标定不能确定运动平面。
4. 设置首脉冲前和末脉冲后的时间窗口，默认各 1 秒。首次处理勾选全部步骤，点击“检查与运行”。已有匹配缓存时，可只执行需要的步骤。

更新跟踪算法或重新标注后，需重新执行视频追踪、TTL 对齐和数据集写入。只打开旧结果不会重新计算轨迹。每次运行都会生成独立的 `run_report_日期_时间_微秒.json`。重跑成功会更新所选 Block，比较两版结果时请另选输出目录。

### 3. 检查同步和轨迹

| 同步等级 | 含义 | 建议操作 |
| --- | --- | --- |
| A | 同步直接通过 | 抽查刺激时刻与五点轨迹 |
| B | 局部异常锚点已剔除，使用前后可靠边沿校正 | 回看橙色区间，受影响的 Trial 可导出，默认不纳入训练 |
| C | 无法可靠对齐，本轮不发布该 Block | 查看运行报告，检查起始编码、LED 区域、视频时间戳和刺激文件 |

紫色区间表示画面缺口。没有影响 TTL 边沿的画面缺口会单独提示。固定帧率 AVI 的时间戳可能由帧号与标称帧率推算，不能单凭时间戳连续就断定没有丢帧。

## 数据集回看与导出

在“数据集回看 → 数据集 → 打开数据集”选择同时包含 `dataset.json` 和 `manifest.csv` 的 **v2 根目录**。先选 Subject，再选 Block，最后选择完整 Block 或某个 Trial。暂停后可以逐帧查看视频、刺激和五点坐标。

时间线上方的金色短线表示点位缺失或匹配不确定。从“点位复核”跳到下一待复核帧，或双击视频打开修正窗口。选中关节点，点击球心并保存。也可以确认现有位置、标为缺失或撤销本帧修正。连续多帧跟错时，建议回到预处理页，在清晰帧重新标注五点并重跑。点位修正不会清除时间缺口或刺激参数差异。

```text
dataset/
├── dataset.json
├── manifest.csv
└── sub-20261214-01/
    └── ses-20261214/
        ├── session_metadata.json
        └── block-B02/
            ├── block_metadata.json
            ├── timeline.csv
            ├── marker_edits.json          # 有手动修正时生成
            └── trial-T01/
                └── trial_metadata.json
```

`manifest.csv` 索引全部 Block。`timeline.csv` 在同一时间轴上分别保存帧行和脉冲行，`row_type` 用于区分两者，`stim_pulse_count` 表示本帧到下一帧之间的脉冲数。`trial_metadata.json` 保存刺激参数和帧范围。帧号从 0 开始，包含起始帧，不包含结束帧。

**需要修正后的坐标时，请使用“数据集 → 导出 Trial”。** 直接读取 `timeline.csv` 得到自动跟踪结果。手动修正按原视频帧号保存在 `marker_edits.json`，回看和导出时应用。点位质量值 0 表示缺失，1 表示有效，2 表示待确认。分析时应逐点检查质量，不能只依赖 Trial 的 `eligible` 字段。

本机回看默认引用原视频。视频移动后可重新定位并校验文件指纹。跨电脑使用时选择“便携打包”，原视频和修正记录会随数据集一起复制。

## 硬件组成与采集

| 组件 | 用途 | 何时需要 |
| --- | --- | --- |
| NUCLEO-F446RE | 生成同步波形，为 ADC 数据和 TTL 边沿计时，通过串口发送数据 | 自行产生同步信号或采集 EMG |
| LED 与同步分路 | 让相机与外部设备记录同一组边沿 | 视频和刺激同步 |
| BL-422I | 记录刺激事件与 TTL 波形 | 采集刺激记录 |
| DECXIN 或其他可录制视频的相机 | 拍摄反光点、LED 和标定板 | 客户端直录使用 DECXIN，外部录像可导入 |
| 一块或两块 ADS1292R | 每块提供两路模拟信号采集 | 双通道或四通道 EMG |

### 选择固件与接线

使用 Keil MDK 打开 [STM32 工程](NeuroMotion_MCU/ads1292_f446re/MDK-ARM/ads1292_f446re.uvprojx)，按实际接线选择 target，再编译和下载。现有 CubeMX 配置只描述双通道。四通道引脚由固件独立配置。

| Keil target | 通道 | DRDY（A / B） | START |
| --- | --- | --- | --- |
| `ads1292_f446re` | 2 | PC7 / — | PB8 |
| `NeuroMotion_4CH` | 4 | PA0 / PA1 | PB8 |
| `NeuroMotion_4CH_Right` | 4，右侧排针 | PB8 / PB2 | PB4 |

四通道共用 DIN、DOUT 和 START，SCLK 分别接 PA5 和 PB3。原始 PA8（D7）回接 PB10（D6）用于硬件捕获实际 TTL 边沿。仅给 LED 和外部设备提供同步时可不接 PB10。完整接法见[面包板图](Docs/NeuroMotion_ADS_Breadboard.svg)、[系统接线图](Docs/NEUROMOTION_SYSTEM_WIRING.html)和[四通道指南](Docs/FOUR_CHANNEL_GUIDE.md)。HTML 接线图请下载后用浏览器打开。

### 录制顺序

1. **视频**。在“相机录制”选择保存目录、分辨率、帧率和首尾缓冲，连接 DECXIN，检查实际帧率。默认 1280 × 960、120 fps。填写不带扩展名的 Block 名，留空则按时间命名。视频保存为 AVI，逐帧到达时间及录制信息保存在 `camera_logs/`。
2. **EMG（可选）**。在“设置”启用实时采集，连接对应串口（921600 baud，8N1）。客户端自动识别双通道和四通道协议。确认预览、采样计数及丢样状态，开始记录。
3. **同步**。确认视频、BL-422I 以及需要的 EMG 记录均已启动，再按 MCU RESET。约 5 秒后 PA8 输出 Barker 起始编码和 1 Hz 方波。三个固件目标都支持不接 ADS 时独立输出 TTL。
4. **结束**。需要结束编码时按蓝色 B1 用户键，等编码结束再停止各端记录。确认文件已保存，将 BL-422I 导出的 CSV 和对应视频按同名规则配对。

四通道模式下，两块 ADC 各自以约 1000 samples/s 连续采样。MCU 用同一 TIM2 捕获 DRDY，客户端每秒更新相对时钟模型，约延迟 0.5 秒输出统一的 1000 Hz 四通道 CSV。缺失样本以 NaN 和质量标记保留。原生 ADC 码和串口二进制另存。1 ms 是输出网格间隔，实际跨板同步误差需要用共同输入信号验证。

## 项目结构与详细文档

| 目录 | 内容 |
| --- | --- |
| [NeuroMotion_GUI](NeuroMotion_GUI/README.md) | Python 客户端、命令行用法、相机配置、算法、测试和 Windows 打包脚本 |
| [NeuroMotion_MCU](NeuroMotion_MCU/README.md) | STM32 固件、Keil 工程、采集和同步逻辑 |
| [Docs](Docs/README.md) | [串口协议 v2](Docs/PROTOCOL_V2.md)、系统接线图和 [ADS1292R 硬件资料](Docs/Electronic%20hardware/) |

仓库不包含实验数据、本机配置、构建产物及厂商相机 DLL。ST 和 ARM 驱动的许可证随源文件保留。
