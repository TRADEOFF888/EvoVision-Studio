# EvoVision Studio

EvoVision Studio 是一款面向 Windows x64 的图像工作台，支持照片色彩分析、RGB 曲线调色，以及 Re-Click 镜头和胶片效果处理。

本仓库的源码来自 `0.1.0-Preview.2.6.6` 完整离线安装包内的 `payload/studio-files.zip`。目录保留了前端、后端和引擎之间使用的相对路径。

## 从哪里读起

| 入口 | 用途 |
| --- | --- |
| [index.html](index.html)、[workspace.js](workspace.js) | 图像工作台的页面、照片载入和编辑流程 |
| [start-client.html](start-client.html)、[reclick-window.html](reclick-window.html) | 启动页和 Re-Click 独立窗口 |
| [backend/server.py](backend/server.py) | 提供页面、图像、任务队列和导出接口的本地 HTTP 服务 |
| [backend/runtime_paths.py](backend/runtime_paths.py)、[dependencies.json](dependencies.json) | 查找 Python 解释器、模型和引擎的位置 |
| [engine/source/work/](engine/source/work/) | 图像处理、镜头效果、胶片渲染及合成的实现 |

## 检查源码

在仓库根目录使用 Python 3.13 运行下面的命令，可以检查 Python 源文件的语法。此检查只编译字节码，无需安装模型或图像处理库。

```powershell
python -m compileall -q backend engine/source/work
```

如果已有与该预览版匹配的处理环境及资源，可以从仓库根目录直接启动后端。下面的命令让服务监听 `127.0.0.1:8766`，并将导入的照片、任务和导出结果写入仓库下的 `.local-data`。

```powershell
python backend/server.py --port 8766 --data .local-data
```

## 发行包与源码的范围

桌面启动器和安装程序在离线包中以编译后的 Windows 程序交付，仓库缺少重建这两个程序所需的工程文件。运行完整的处理流程还需另备匹配的 Python 环境、PyTorch 等库、Depth Anything 3 的其余实现与模型权重，以及胶片渲染用的其他标定数据和 ICC 色彩配置文件。界面的内置样片和预览图也随离线包单独分发。

## 第三方源码和数据

- **胶片引擎**保留了 Andrea Volpato 的 Spektrafilm 0.3.4、发行包中的修改，以及按 GPL 第 3 版发布的胶片命令行转换器。Spektrafilm 的上游提交为 `3bb2c2d2801ff68b92019cf1dbcbb133d60832bc`。[引擎源码](engine/source/work/camera_studio_next/vendor/spektrafilm/) · [GPL 许可](engine/source/work/camera_studio_next/vendor/spektrafilm/LICENSE) · [转换器说明](engine/source/work/camera_user_app/deploy/film_isolation/public/README.md)
- **胶片与相纸配置**包含 Andrea Volpato 的 28 份 Spektrafilm profile JSON，依照随包的 CC BY-SA 4.0 条款分发。[配置文件](engine/source/work/camera_studio_next/vendor/spektrafilm/src/spektrafilm/data/profiles/) · [配置数据许可](engine/source/work/camera_studio_next/vendor/spektrafilm/SPEKTRAFILM_LICENSE.txt)
- **深度估计**保留了后端随包使用的 Depth Anything 3 视觉变换器适配文件。该文件保留 Meta Platforms 及关联方的版权声明，采用 Apache-2.0 许可。[适配源码](backend/nested_vendor/depth_anything_3/model/dinov2/vision_transformer.py) · [Apache-2.0 许可](licenses/DA3-Apache-2.0.txt)

完整离线包使用的第三方项目、两套深度模型的固定修订与各自许可可查阅[发行包组件清单](licenses/SOURCES.json)。EvoVision 自有代码的开源许可证待选定。
