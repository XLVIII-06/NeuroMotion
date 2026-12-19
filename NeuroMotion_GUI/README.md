# NeuroMotion GUI

NeuroMotion GUI 是 NeuroMotion 系统的 Python 桌面客户端，支持 NUCLEO-F446RE + 单 ADS1292R 双通道及双 ADS1292R 四通道，整合五反光点追踪、像素/毫米坐标换算、LED→TTL、公共时间轴对齐与同步回放。可以在客户端录制 DECXIN 视频，也可以直接导入已有视频离线分析。电脑端控制连接和记录，MCU 仍由手动复位启动。

本说明中的命令均在 `NeuroMotion_GUI` 目录中运行；系统入口和目录概览见 [系统说明](../README.md)，MCU 工程见 [固件说明](../NeuroMotion_MCU/README.md)。

## DECXIN 相机录制

打开“相机录制”页，先选择分辨率、帧率、保存目录和首尾缓冲，再连接相机。只连接一台 DECXIN CAMERA（1BCF:2D4F），关闭原 demo 和其他占用它的程序。默认 1280 × 960、120 fps、前后各 250 ms。支持 800 × 600、640 × 480、320 × 240，帧率框可输入 1–120 的整数。调整这些规格前先停止录制并断开相机。更换分辨率后请使用对应分辨率的相机内参并重新核对标注。

120 fps 走相机自由运行模式，初始沿用设备曝光。低于 120 时请求 SDK 软件定频，初始手动曝光 1000 μs、UVC 增益 110。就绪时可调整曝光（1–8333 μs）和增益（0–255），或恢复启动参数。部分组合可能达不到目标，实收偏差超过 5% 时不能开始录制。设备正常关闭时恢复手动修改前的参数。预览抽帧独立刷新，保存直接封装原始 MJPG。

填写不带扩展名的 Block 名，如 `2026-12-14_B01`，留空使用时间戳。开始录制后再复位 MCU，确保录入完整 LED 起始编码，实验结束后点击停止并等到就绪。下一段直接更换 Block 名。默认保存至 `recordings`。同名视频和相机日志不会被覆盖。按实际码率预留空间，剩余不足 512 MiB 时会停止。先结束录制再进行大批量预处理。

- `2026-12-14_B01.avi` 为固定标称帧率视频，可直接与同目录的 `2026-12-14_B01.csv` 刺激文件配对。
- `camera_logs/2026-12-14_B01.csv` 为主机逐帧到达时间和 CRC32。relative_ms 相对 START 指令，预录可为负值。主机时间不代表曝光时间。离线同步仍使用视频 PTS 和共同 TTL。
- `camera_logs/2026-12-14_B01.json` 记录实际帧率、最长收帧间隔、设备参数、首尾缓冲、结束原因和原码摘要。录制前帧率检查不能保证全程无丢帧。

勾选“本机 TCP 控制”时，连接相机后监听 127.0.0.1:18765。每次新连接发送一行以 LF 结尾的 ASCII 指令，读取一行 JSON。支持 STATUS、START、STOP、SET 1000 110、RESTORE 和就绪时的 QUIT。本机其他进程也能控制，单纯手动操作可取消勾选。原 demo 的 control.py 可继续使用。无界面示例为 `python -m neuromotion.camera.recorder --size 800x600 --fps 60 --pad-ms 250` 或 `NeuroMotion.exe --camera --size 800x600 --fps 60`，先 STOP 再 QUIT。

从源码构建录制功能时，需要 64 位 Windows 和 Nori Xvision 10.00.10 的 `Libraries/win64/Nori_Xvision_API_x64.dll`，放到 `neuromotion/camera/` 后再构建。该厂商 DLL 在本地打包，Git 忽略。当前录制验证使用 OpenCV 5.0.0 FFmpeg 后端，要求支持 VIDEOWRITER_PROP_RAW_VIDEO。未连接相机时其他页面可独立使用。

## 动捕与刺激实验预处理

启动后默认打开“数据预处理”。在窄窗口中，用底部的“文件与设置”和“返回标注”在侧栏与画面之间切换。实时 EMG 可在“设置”中启用。

在“数据预处理”选择实验文件夹。程序按同名 MP4 或 AVI 与 CSV 配对（视频扩展名不区分大小写），并从 Subject/Session 参数表读取 Block 归属。多份表有重名时可指定参数表。选中某个 Block，在原始视频第一帧依次点击髂嵴、大转子、膝外侧、外踝和趾部，切换到“框选 LED”拖出发光区域，拖动时显示原始视频像素宽高。松手确认，按 Esc 取消。需要修正轨迹时跳到清晰帧重标五点。可加载内参 JSON 或从标定视频计算内参，并指定每个 Block 的棋盘格帧。

标定、预处理、回看和便携打包均支持 MP4 和 AVI，具体编码需能由客户端解码。同一目录内同名的两种视频会提示冲突，请将其中一个移到其他目录。便携包原样复制视频，保留相应扩展名并校验 SHA-256。逐帧时间取自解码器，以首帧为零点。固定帧率 AVI 的时间可能由帧号和标称帧率生成，无法据此证明相机曝光时间或排除录制时丢帧。同步质检以 LED 和 BL-422I 的共同 TTL 边沿为依据。

参数表按列名读取，`波宽（ms）` 与 `波间隔（ms）` 可交换顺序。`组别Block` 可填完整文件名主干（如 `2026-12-07_B02`），也可填同一 Session 的简称（如 `B02`）。一个简称对应多个文件名时，预检会列出候选项。刺激通道和备注随 Trial 保存。在含 Forward 或 Backward 方向标注的 Block 内，单独的 `-` 表示无显著运动响应，空白表示未标注。“数据集回看”会同时显示触点组合和人工记录的方向。

单击列表行同时预览并切换勾选状态。用方向键只切换预览，空格切换勾选。单脉冲各为一个 Trial，同一串的脉冲合并为一个 Trial。时间窗默认从首脉冲前 1 秒至末脉冲后 1 秒。“应用到所选 Block”只更新已勾选项的两个时间值。点击“检查与运行”确认输入、输出、缓存和所选步骤，建议先选新输出目录。遇到缺失依赖，可补选步骤并再次检查。处理结束后从“数据集回看”页的“数据集”菜单手动打开目录，或在左侧选择失败项重新检查。勾选“处理时预览追踪”可在视频分析期间查看最新画面、帧号和五点位置。预览按界面刷新速度更新，数据集仍逐帧写入。追踪器从手动标注学习球径和亮度，在当前帧先定位附近的点，再扩大范围寻找快速移动的点。无法确认位置时保留空值。连续丢失至少 6 帧后重新找到的点带问号，需在清晰帧重标五点，确认后重新处理。

同一输入、设置和追踪版本可复用已有结果。更新追踪器后需勾选“视频、标定与追踪”“TTL 对齐”和“写入数据集”，建议另选空输出目录并同时勾选导入，以便保留旧结果。只打开已有数据集不会更新坐标。每次正式运行在输出根目录生成 `run_report_日期_时间_微秒.json`，记录运行 ID、缓存、异常原因、质量和本轮发布状态。旧报告不覆盖，成功重跑仍会更新所选 Block。取消或失败时请按本轮报告核对，已有数据集可能来自上次成功运行。

同步 A 表示直接通过，B 表示已排除局部长帧上的异常 TTL 锚点并经双侧校正，C 表示同步失败且本次不发布。首次使用新策略请勾选“TTL 对齐”和“写入数据集”。导入和视频缓存匹配时无需重跑。旧数据缺少质量字段时显示未分级。

回看页“数据集”菜单可定位下一校正区间（橙色）、画面缺口（紫色）或时间待复核 Trial。“参数与坐标”列出具体范围。校正区间内的 Trial 保留导出且默认不纳入训练。单纯的画面缺口只提示复核。CSV 中 sync_corrected 标记局部校正，video_gap 在帧行表示到下一帧之间有画面缺口，在脉冲行表示事件发生在缺口内。两列空白表示未知。新版默认写入 `dataset`，同一输出位置已有旧版时写入旁边的 `dataset_v2`。

新版数据集按 Subject、Session、Block、Trial 分层。根目录的 `manifest.csv` 可定位各个 Block。每个 Block 的 `timeline.csv` 将五点坐标和刺激标记放在同一时间轴上。`row_type` 区分视频帧与脉冲，`stim_pulse_count` 记录本帧至下一帧之间的脉冲数。每个 Trial 目录的 `trial_metadata.json` 保存参数和帧范围。范围使用原视频的零基帧号，右端不含，和 CSV 行号无关。

在“数据集回看”选择同时含有 `dataset.json` 和 `manifest.csv` 的 v2 根目录，即可查看完整 Block 或 Trial 的视频、刺激参数、TTL 状态和髂嵴参考棍图。在“数据集”菜单可以导出 Trial、跳到下一脉冲或待复核帧、切换 Trial、重新定位视频及便携打包。短屏自动收起数字详情，点“参数与坐标”查看完整数值。

回看按视频时间戳匹配画面和坐标。播放时若界面刷新落后，会跳到当前应显示的帧。需要检查快速屈伸的每一帧时，选 0.25 倍速或暂停后点“前一帧”“后一帧”。播放速度不影响预处理和存储的帧数。

命令行可加载从工作台保存的设置。只加 --step import 可单独预检 CSV 与参数；省略 --step 时运行全部步骤。

~~~powershell
python main.py experiment --folder F:/experiment/session --settings F:/experiment/settings.json --output output/my_session
python main.py export-trial --dataset output/my_session/dataset --block '20261130#1/20261130/2026-11-30_B15' --trial T03 --output B15_T03.csv
~~~

Python 中可用 `neuromotion.trial_dataset.TrialDataset` 的 `blocks`、`trials` 和 `load` 方法读取帧序号、相对时间、像素、毫米坐标、质量和掩码。Trial 元数据的 `eligible` 字段可用于训练筛选。便携打包会复制索引、派生数据与源视频。实时 EMG 位于导航末尾，可在“设置”切换显示。内参计算和加载位于“02 视频标注”。下文旧工具页的操作说明仅供独立诊断脚本参考，主界面不再显示这些页面。

## 启动

Windows 用户可直接双击本目录的 **`NeuroMotion.exe`**，无需先运行 CMD 或安装 Python。运行时需要同目录的 `NeuroMotion.pkg` 和 `NeuroMotion.runtime/`。搬移程序时将 EXE、PKG 和整个运行库目录放在一起。默认记录保存在 EXE 同目录的 `sessions/`，处理结果在 `output/`，请选择有写入权限的目录。

源码运行方式：

```powershell
python -m pip install -r requirements.txt
python main.py gui
```

也可双击 `NeuroMotion.pyw` 或 `Start_NeuroMotion.cmd`。CMD 优先启动已有 EXE；没有 EXE 时优先使用本工程 `.venv`，否则使用系统 Python。启动错误写入 `startup_error.log`。界面使用 Python/Tkinter，实时数据保存独立于界面刷新。

在 Windows 上从源码构建 EXE：

```powershell
python -m pip install -r requirements-build.txt
python scripts/build_windows.py
```

构建临时文件和日志在 `build/windows/`。脚本用双通道和四通道模拟输入验证打包后的 Tk 界面、采集写盘及视频和图表依赖。验证通过后，安装 EXE、PKG 和运行库目录到本目录，旧程序备份到 `build/windows/archive/`。重新构建前请关闭正在运行的客户端。Git 保留构建脚本、规格及依赖声明。

## 实时采集

在“实时采集”页选择真实串口，设备参数固定为 921600 baud、8N1，自动识别双通道 v1 / 四通道 v2。连接后可预览，点击“开始记录”创建独立实验目录。先开始电脑记录和相机录像，再手动复位 MCU，以录到起始编码。需要结束编码时，先操作 MCU 停止按键并完整录入编码，再停止电脑端记录。四通道须按 [接线说明](../Docs/FOUR_CHANNEL_GUIDE.md) 使用新固件，不能沿用 PC7 DRDY 接线。

四通道保留两板独立时钟，MCU 连续测量 DRDY，客户端每秒更新模型，直接输出公共 1000 Hz 四路表和约延后 0.5 秒的显示。主表为已对齐/重采样值，原生 ADC 码和二进制另存。某板缺样时仅其通道为 NaN 并标记；缺口不被隐藏插值。原生接收、原生保存和四路网格计数分别显示，另显示 A/B 测得采样率、相对 ppm、缓存与模型状态。约 20 秒自动生成固定参考，实际输出继续采用持续模型。

“停止记录”会在后台完成已接收数据的收尾和关闭，它不向 MCU 发送停止命令。断开、异常和写盘失败会保留已有数据与状态报告。采集和离线重型任务互斥，停止记录后先断开预览，再分析视频或载入回放。

真实串口使用独立接收线程持续读取，解析、时钟拟合和写盘仍由一个有序线程完成。应用层接收缓冲最多 256 KiB，不依赖驱动是否接受缓冲大小请求；积压过大、溢出或断线会明确报错并保留记录。记录报告同时保存帧错、原生序号缺口、包序号缺口及接收缓冲诊断，MCU 错误计数为零不能单独证明电脑端没有丢数据。

各路未滤波值、滤波值和 TTL 均保存，四通道的原生码另存 `native_samples.csv`。支持高/低通、50 Hz 陷波及默认关闭的 MAD 去尖峰；可点击“EMG 20–200 Hz”应用频带。在线修改会记录生效会话和网格序号，滤波重新预热期间有质量标记。原生值不经过这些处理；“暂停画面”不暂停记录。

“坐标设置…”提供 1 ms–60 s 的时间窗口、秒/毫秒单位、实时跟随和手动起止时间，以及各通道的自动/手动纵轴。手动范围可按 µV 或 mV 输入，显示单位可独立固定或自动切换；自动模式在可视量程达到 1000 µV 时显示 mV。各路纵轴默认独立，勾选联动后全部通道共用量程，解除后恢复原有独立设置。点击“应用”统一校验；无效输入保留当前视图。采集初期不足窗口时仍显示完整设定范围，例如只有 2 秒数据时，默认横轴仍为 0–10 s。

图内滚轮缩放共享时间轴，左键拖拽平移；按住 Shift 使用滚轮或拖拽调整当前通道纵轴。双击 EMG 图恢复自动纵轴和实时跟随。暂停或操作横轴会固定当时最近 60 秒缓存供查看，后台采集、写盘及统计继续推进；“恢复实时”回到最新数据并保留纵轴设置，“重置坐标”恢复默认 10 秒和独立自动量程。重新连接或检测到 MCU 新会话时，历史副本自动清除。TTL 始终标为 0/1。显示设置仅在本次运行中有效，不写入配置或实验文件。同步回放共享刻度与布局修复，保留原有公共时间与播放操作。

首帧到达前滚动图表只调整跟随窗口，不能冻结空历史；单击图表也不会暂停，实际拖动后才平移。实时页会提示尚未收到样本、已有串口字节但无有效样本，以及超过 2 秒没有新样本的输入停滞。“恢复实时”仅改变显示状态，不会发送 MCU 启动命令。输入停滞时保留已有曲线和后台记录状态；先检查采集计数和控制线连接，PWDN 应接到 PC8。

没有硬件时可选择“模拟输入”或“二进制回放”，在开始记录后推进，界面和清单会标明来源。倍率 1 表示按原速推进，0 表示加速执行。模拟输入重新开始一轮起始编码时，先断开再连接。软件回放不能代表真实串口硬件验收。

## 独立视频分析与标定

“视频分析”页不要求 EMG，可以仅提取 LED、仅追踪反光点，或两者共享解码。LED ROI 使用原始完整帧坐标；提供内参后，反光点 ROI 在去畸变完整帧中选择。没有标定也可输出原始像素诊断，毫米坐标需要相机内参和同一运动平面的单应矩阵。

本实验默认 5 个点。用户提供的 Q12-50-3 标定板为 11×8 个内角点、3.0 mm 方格。商品示意图只确定规格；“相机标定”页要使用实际相机拍摄的图片及棋盘格视频帧。相机、镜头、焦距、分辨率和运动平面改变后需重新标定。

```powershell
python main.py calibrate-intrinsics --images "F:/experiment/calibration/*.jpg" --output F:/experiment/intrinsics.json --cols 11 --rows 8 --square-mm 3
python main.py calibrate-plane --video F:/experiment/video.mp4 --intrinsics F:/experiment/intrinsics.json --frame 0 --output F:/experiment/homography.json --cols 11 --rows 8 --square-mm 3
```

至少需要 3 张可检测棋盘的图片，建议准备多角度、覆盖画面不同区域的清晰照片。内参与平面标定默认分别检查 RMS ≤2 px、≤1 mm。平面单应矩阵不能补偿反光点离开运动平面的误差。

## 时间对齐与同步回放

停止记录后可在实时采集页查看 CSV 保存路径。导入对应视频后，可直接运行一键处理，也可选择已完成的“视频分析”结果，校验源视频哈希后复用数据。毫米模式要求有效标定；明确勾选“先验证像素坐标”时可先融合像素轨迹，毫米列留空。仅同步验证模式可用于只有 LED 的样例。

公共零点是起始编码首位变高。程序支持固件先启动 TTL、后启动 ADC 导致 EMG 首个上升沿不可见的情况。至少匹配 10 个稳定边沿，拟合补偿偏移和时钟速率差；默认 RMS 和最大残差均不得超过一个视频帧。没有结束码时允许覆盖区间外的正常尾部差异；覆盖区间内的漏边沿、额外跳变、错误会话和结束码不一致会拒绝。

“同步回放”页载入对齐结果，或点击“载入当前结果”。首次载入校验处理产物及视频并建立磁盘索引，随后可拖动公共时间、播放/暂停、逐帧查看、选择倍率及原始/滤波支路。视频叠加当前帧的检测点，旁表显示五点像素/毫米坐标和状态，各路 EMG 显示同一公共时间竖线。长遮挡后重新分配的 ID 带问号和 `reacquired_unverified`，不会自动视为身份已确认。

## BL-422I 刺激标注与三源回放

“BL 刺激数据”页可独立读取第二通道 TTL CSV，预览电压和事件；不读取 ELE。支持 GB18030、UTF-8/BOM 导出格式，检查采样率、行数、序号、时间和电压单位。`Stimulate: …mA` 作为单脉冲开始的文字标注，保留 0 和负电流设定；未知文字及未知脉宽保留。可逐条填写脉宽/备注，或将同一脉宽应用全部，再另存参数 CSV。原始 BL 文件不修改。

在“时间对齐”页加入同次实验的 BL CSV 和可选参数表，其余 EMG、视频、ROI、标定流程照常。BL 直接与 MCU 的 TTL 匹配，视频单独匹配 MCU；只在三路可信覆盖交集导出主融合表。报告提供真实起始边沿、频差、仿射或分段映射、留一验证残差；缺少起始或存在不可解释的缺边沿时拒绝同步。事件表仍保存覆盖外标注，不向覆盖外推算时间。无 BL 时保留原有双源流程。

新版结果含 `result_manifest.json`、`replay_signals.csv` 及轨迹/帧/事件等处理产物，重新回放无需原始 EMG 和 BL CSV。原视频仍需可访问；移动后点击“重新定位视频”，仅接受内容哈希相同的视频。“打包回放”将视频和必需产物复制到新目录，使用相对路径，可搬移；可选附带原始文件。打包中止不会产生有效完成清单。旧版结果继续通过原索引方式打开。

回放新增紫色事件标线、事件列表、上一/下一刺激及双击跳转。电流显示为设定 mA，脉宽显示 ms，缺失值显示“未知”。这些文字时刻不等于已校准的实际刺激输出时刻，不能据此宣称毫秒级绝对生理潜伏期。

```powershell
python main.py inspect-bl --csv <BL第二通道.csv> --output output/bl_inspection_new
python main.py run --config <配置.json> --bl-csv <BL第二通道.csv> --stimulus-parameters <纸面参数.csv>
python main.py package-replay --result <同步结果目录> --output <新便携目录>
python scripts/validate_bl_replay_scale.py --output output/bl_scale_new
```

索引使用连续时间列和磁盘窗口读取，定位不重复扫描整张 CSV。源文件改变后需重新处理或重建索引。TTL 残差不能量出 ADS 数字滤波、LED、曝光和滚动快门的固定延迟，滤波曲线也没有被自动做相位补偿。

## 实验文件与输出

每次记录的 `session.json` 标识来源和状态，`acquisition/` 保存 `emg.csv`、`serial.bin`、`filter_events.jsonl`、`acquisition_report.json`。四通道另保存 `native_samples.csv`、`metadata.json`、`sync_edges.csv`、`clock_models.jsonl` 和 `clock_reference.json`，请按整个实验目录保管，视频对齐依赖实测边沿台账。未正常结束的记录保留 `emg.partial.csv` 和未完成状态，正式对齐会拒绝把它当作完整记录使用。

独立视频结果包含 `video_analysis_report.json`、TTL 或帧时间表、轨迹及可复用缓存。正式对齐生成 `video_ttl.csv`、`frame_alignment.csv`、`ttl_edge_matches.csv`、`data_gaps.csv`、`alignment_report.json`、`qc_alignment.png`；完整融合另生成 `tracking.csv`、`aligned_by_frame.csv`、`aligned_by_emg_sample.csv`，保留原始及滤波支路。

两种主表保留原始索引和公共时间。默认 EMG 不跨缺样插值，滤波值不跨设置修订边界插值；轨迹不在帧覆盖外外推。30 分钟、1 kSPS、5 点的样本长表约 900 万行，需要较大磁盘空间和导出时间；程序显示估算并支持取消导出，原始采集文件保持不变。

每次派生处理选择新输出目录。结果页可生成 30 帧/150 行人工抽查包，填写 LED、点 ID、像素位置和已知平面距离记录；生成模板不会自动把真实实验验收标为通过。

## 命令行

```powershell
python main.py record --port COM3 --output sessions/experiment_01
python main.py record --simulate --seconds 10 --speed 1 --output sessions/demo_01
python main.py record --simulate --channels 4 --seconds 30 --speed 1 --output sessions/demo_4ch_01
python main.py record --replay sessions/demo_01/acquisition/serial.bin --speed 0 --output sessions/replayed_01
python main.py analyze-video --video experiment.mp4 --output output/led_01 --led-roi 350,850,250,250
python main.py analyze-video --config config.full-example.json --output output/video_01
python main.py run --config config.full-example.json --video-analysis output/video_01 --output output/aligned_01
python main.py index-replay --result output/aligned_01
python main.py review --result output/aligned_01
```

`config.full-example.json` 与 `config.sync-template.json` 中的文件路径和 ROI 要替换成实际数据。仓库不含实验原始数据；本地 `config.sync-example.json` 若存在则优先供“载入同步样例”使用，不随 Git 提交。无效视频时间戳默认拒绝，只有确认固定帧率后才能显式允许 FPS 回退。GUI 导入 JSON 的相对路径相对于配置文件解析，保存配置使用绝对路径。

## 验证与执行状态

```powershell
python -m unittest discover -s tests -v
python main.py validate-integration --output output/integration_validation_new
python -u scripts/validate_acquisition_long.py --output output/acquisition_long_new
python -u scripts/validate_replay_long.py --acquisition output/acquisition_long_new --output output/replay_long_new
python scripts/validate_four_channel_clock.py --seconds 1800 --output output/clock_4ch_new.json
python scripts/validate_four_channel_acquisition.py --seconds 1800 --output output/acquisition_4ch_new
python scripts/validate_four_channel_fusion.py --output output/fusion_4ch_new
python scripts/validate_four_channel_serial.py --port COM5 --seconds 1800 --output output/serial_4ch_new
python scripts/validate_four_channel_analog.py --acquisition output/serial_4ch_new/session/acquisition --output output/analog_4ch_new --min-duration 1800
```

整体软件验证保留合成二进制、后台采集 CSV、独立视频结果、两种融合表、同步回放索引和报告。长采集脚本验证 30 分钟等效的 180 万样本；长回放脚本检查 30 分钟数据的随机定位，使用显式合成几何/时间真值，不等同于真实硬件或 900 万行全量导出验收。

实测操作见 [实验检查清单](../Docs/EXPERIMENT_CHECKLIST.md) 与 [四通道接线说明](../Docs/FOUR_CHANNEL_GUIDE.md)，输入协议见 [输入格式](../Docs/INPUT_FORMAT.md)。四通道新增协议、漂移重采样、缺样/复位、原生二进制重放、视频融合、磁盘回放及四档 Tk 字体比例测试。113项回归及最终EXE真实串口、便携检查已通过；修复接收缓冲后三十分钟真实记录完整，1Hz共同模拟输入边沿观测满足跨板1ms门槛。当前动态接线最终整套断电及60秒复核也已通过；整个20–200Hz模拟频带、真实动物EMG/动作及五点视频毫米尺度仍须由相应实测数据确认。计划、执行状态、测试报告和实验数据保留本地，不随 Git 发布。

可用 `python scripts/preview_axes_ui.py` 打开明确标识的模拟显示窗口；该脚本不连接设备或写入采集文件。运行 `python scripts/validate_axes_layout.py --result <已有对齐结果目录>` 可复核实际实时页、设置窗口和回放页在四档字体缩放下的控件边界。

共同模拟输入验收仅用于无动物的已知同源台架，先按 [TTL 测试说明](../Docs/TTL_TEST_GUIDE.md) 完成电平核对；不要对不同肌肉调用该方法来校正真实激活差异。诊断工具报告50%边沿观测值、噪声估计及原生/固定参考对照，不修改采集文件或时钟模型。
