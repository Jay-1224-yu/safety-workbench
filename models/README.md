# 视频逐帧检测

随项目提供 [OpenCV Zoo NanoDet-Plus](https://huggingface.co/opencv/object_detection_nanodet) 的原始 ONNX 权重。文件来自 [OpenCV Zoo 模型目录](https://github.com/opencv/opencv_zoo/tree/main/models/object_detection_nanodet)，许可见 [Apache 2.0](nanodet-license.txt)。运行时从本地加载，不下载权重。

- 文件名为 object_detection_nanodet_2022nov.onnx
- SHA-256 为 4b82da9944b88577175ee23a459dce2e26e6e4be573def65b1055dc2d9720186

轻量模型负责定位人员和常见车辆。安全帽佩戴情况、专用施工机械及其他隐患由既有施工图像模型在关键帧判断。视频中的目标编号只在本段录像内有效。

上游来源为 OpenCV Zoo，贡献者 Sri Siddarth Chakaravarthy。随库文件保留原始权重，未作修改。上游授权说明见[模型卡的 License 小节](https://huggingface.co/opencv/object_detection_nanodet#license)。
