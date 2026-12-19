# NeuroMotion 文档

使用说明见 [GUI 说明](../NeuroMotion_GUI/README.md) 与 [MCU 说明](../NeuroMotion_MCU/README.md)。本目录随仓库保留 [四通道接线与使用](FOUR_CHANNEL_GUIDE.md)、[v2 字节协议](PROTOCOL_V2.md)。

[硬件资料](Electronic%20hardware/)包含芯片手册、模块原理图、尺寸图和正反面照片。实施计划、执行状态和验证报告保留在本地。自动化测试源码在 `NeuroMotion_GUI/tests/`。实验数据和构建产物保留在本地。

文档中的 `output/`、`sessions/`、`scripts/` 和 Python 命令以 `NeuroMotion_GUI` 为工作目录。

当前四通道接线见 [NeuroMotion 系统接线图](NEUROMOTION_SYSTEM_WIRING.html)，包含 ADS 同排跳线、右侧 DRDY、TTL 回接和 LED/BL 分压。ADS 面包板接线图提供 [PNG](NeuroMotion_ADS_Breadboard.png) 和 [SVG](NeuroMotion_ADS_Breadboard.svg)。原 PA0/PA1 固件的引脚差异见四通道接线说明。

BL-422I 第二通道 TTL、单脉冲标注、纸面参数表、三源融合和便携回放的使用步骤见 GUI 说明中的“BL-422I 刺激标注与三源回放”。原始实验资料与标定输出继续仅保留本机。
