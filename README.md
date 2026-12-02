# EvoVision Studio

EvoVision Studio 是一款在 Windows x64 本地运行的图像工作台。你可以导入照片、查看直方图并用 RGB 曲线调色，也可以配置 Re-Click 镜头和胶片引擎，模拟景深与胶片成像。

**[首个源码预发布版 · 0.1.0-Preview.2.6.6](https://github.com/TRADEOFF888/EvoVision-Studio/releases/tag/0.1.0-Preview.2.6.6)** · 发布页提供源码压缩包、版本变化和离线版依赖版本。模型权重、预构建运行时和 Windows 安装程序需另行准备。

## 主要功能

- **导入与调色**：读取 PNG、JPEG、TIFF、WebP、BMP、RGB OpenEXR 和 Radiance HDR。工作台以 32 位浮点线性 sRGB 处理像素，支持查看 RGB 直方图、调整总曲线和单通道曲线。
- **Re-Click 镜头**：按点或区域对焦，调整焦距和光圈。2.6.6 会分阶段显示照片深度、近景、远景和虚化强度，切换镜头时会提示能否复用已有结果。
- **胶片模拟**：选择胶片和相纸，模拟曝光、显影、印片和扫描，并可调整颗粒与光晕。
- **导出**：需要继续处理线性图像时，可导出 32 位浮点 TIFF 或 OpenEXR。需要 sRGB 图像时，可导出 8/16 位 PNG 或 16 位 TIFF。

## 从源码启动

### Windows 一键启动

1. [下载含启动脚本的最新源码 ZIP](https://github.com/TRADEOFF888/EvoVision-Studio/archive/refs/heads/main.zip)，完整解压到可写目录。打开含 `README.md` 的文件夹，双击 **[Start-EvoVision.cmd](Start-EvoVision.cmd)**。上方预发布版链接保留的是发布当时的源码快照。
2. 启动脚本会查找 **64 位 Python 3.13**。如果尚未安装且系统有 WinGet，按提示选择 `Y`，脚本会为当前用户安装 Python 并继续。没有 WinGet 时，可在 Python 官网选择 3.13.x 的 **Windows installer (64-bit)**，安装后再次双击脚本。[Python 官方 Windows 下载页](https://www.python.org/downloads/windows/)
3. 首次启动会创建项目专用的 `.venv`，联网安装 [requirements.txt](requirements.txt) 中的五个基础库。就绪后会在默认浏览器打开 [http://127.0.0.1:8766/](http://127.0.0.1:8766/)。点击 **导入照片**，选择自己的 PNG 或 JPEG，调整曲线后即可导出 PNG。

以后双击同一脚本即可复用已安装的依赖；工作台已在运行时，会重新打开原来的服务。使用期间请保留首次启动的终端窗口，按 `Ctrl+C` 可停止服务。照片、任务、缓存和导出文件保存在 `.local-data`。镜头模型与胶片运行时均按需另装。内置样片和部分预览素材随完整离线包分发。

### 使用 PowerShell 手动启动

如果偏好命令行，在 Windows x64 上安装 Git 和 64 位 CPython 3.13（离线版使用 3.13.8），然后运行：

```powershell
git clone https://github.com/TRADEOFF888/EvoVision-Studio.git
cd EvoVision-Studio
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:EVOVISION_MAIN_PYTHON = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $env:EVOVISION_MAIN_PYTHON .\backend\server.py --port 8766 --data .local-data
```

终端输出 `"ready": true` 后，在浏览器打开 [http://127.0.0.1:8766/](http://127.0.0.1:8766/)。服务仅监听本机。默认端口被其他程序占用时，可将 `--port 8766` 改成其他空闲端口，并使用终端打印的地址。

### 检查服务和组件

在另一个 PowerShell 窗口运行：

```powershell
Invoke-RestMethod http://127.0.0.1:8766/api/health |
    Select-Object ok, workspaceVersion, mainRuntimeAvailable, modelAvailable, filmRuntimeAvailable
```

`ok` 为 `True` 表示服务已响应。基础环境中 `modelAvailable` 和 `filmRuntimeAvailable` 可以为 `False`。这两个字段分别检查权重文件和胶片解释器是否存在，完整渲染还需下列资源。

## 按需安装渲染组件

以下命令从仓库根目录运行。配置完成后重新执行上面的启动命令，使服务读取新环境。

### Re-Click 深度与镜头

1. 在主环境中安装推理依赖。下面默认安装 CPU 版。使用 NVIDIA GPU 且驱动兼容 CUDA 12.8 时，将第一行网址末尾的 `cpu` 改为 `cu128`。离线版使用 PyTorch 2.8.0 和 torchvision 0.23.0。[PyTorch 官方版本与安装索引](https://pytorch.org/get-started/previous-versions/#v280)

   ```powershell
   $torchIndex = 'https://download.pytorch.org/whl/cpu'
   .\.venv\Scripts\python.exe -m pip install safetensors omegaconf einops addict imageio tqdm
   .\.venv\Scripts\python.exe -m pip install torch==2.8.0 torchvision==0.23.0 --index-url $torchIndex
   ```

2. 补齐与该版本匹配的 Depth Anything 3 实现。已有同版完整离线环境时，把其中 `backend/nested_vendor/depth_anything_3/` 的内容按原路径补入源码树，保留仓库中的 `model/dinov2/vision_transformer.py` 适配文件。[上游源码与组件清单](licenses/SOURCES.json)
3. 从固定修订下载 `model.safetensors` 和 `config.json`，将两者放入 `models/da3nested-giant-large-1.1/`。如已在其他位置存放，可将 `EVOVISION_V6_MODEL_FILE` 设为权重文件的绝对路径，并将配置放在其旁边。权重采用 CC BY-NC 4.0，预期 SHA-256 见依赖清单。[固定版本模型文件](https://huggingface.co/depth-anything/DA3NESTED-GIANT-LARGE-1.1/tree/b2359bdf726fb44ef62acca04d629dcf158053e7) · [依赖清单](dependencies.json)

### 胶片渲染

胶片引擎使用独立的 Python 3.13 环境和仓库内带修改的 Spektrafilm 0.3.4。已有同版离线环境时，可直接将 `EVOVISION_FILM_PYTHON` 设为其中 `runtime/film/python.exe` 的绝对路径。自行配置时，在仓库根目录运行：

```powershell
py -3.13 -m venv .venv\film
.\.venv\film\Scripts\python.exe -m pip install numpy scipy Pillow tifffile colour-science scikit-image matplotlib opt-einsum numba OpenImageIO pyFFTW rawpy exiv2 lensfunpy
$env:EVOVISION_FILM_PYTHON = (Resolve-Path .\.venv\film\Scripts\python.exe).Path
```

两种方式都需要为引擎补齐同版光谱滤镜、查找表（LUT）和 ICC 配置。将对应文件按原目录放入 `engine/source/work/camera_studio_next/vendor/spektrafilm/src/spektrafilm/data/` 下的 `filters/`、`luts/` 和 `icc/`。仓库已包含胶片与相纸的 profile JSON。离线版使用的具体库版本见[预发布说明](https://github.com/TRADEOFF888/EvoVision-Studio/releases/tag/0.1.0-Preview.2.6.6)，转换器的输入输出见[胶片转换器说明](engine/source/work/camera_user_app/deploy/film_isolation/public/README.md)。

## 从哪里读起

| 入口 | 用途 |
| --- | --- |
| [index.html](index.html)、[workspace.js](workspace.js) | 图像工作台的页面、照片载入和编辑流程 |
| [start-client.html](start-client.html)、[reclick-window.html](reclick-window.html) | 启动页和 Re-Click 独立窗口 |
| [backend/server.py](backend/server.py) | 提供页面、图像、任务队列和导出接口的本地 HTTP 服务 |
| [backend/runtime_paths.py](backend/runtime_paths.py)、[dependencies.json](dependencies.json) | 查找 Python 解释器、模型和引擎的位置 |
| [engine/source/work/](engine/source/work/) | 图像处理、镜头效果、胶片渲染及合成的实现 |

在仓库根目录可单独检查 Python 源文件的语法，此检查无需安装模型或图像处理库。

```powershell
py -3.13 -m compileall -q backend engine/source/work
```

## 发行包与源码的范围

本仓库的源码来自完整离线安装包内的 `payload/studio-files.zip`，保留了前端、后端和引擎间的相对路径。上述步骤启动的是浏览器工作台。Windows 桌面窗口使用 WebView2 x64；桌面启动器和安装程序以编译后的程序随离线包交付，重建它们所需的工程文件未包含在此次源码发布中。

## 许可证

EvoVision Studio 的原创源代码采用 Apache License 2.0（`Apache-2.0`），包括前端、Python 后端和渲染引擎中由项目编写且未另行标明许可的部分。[许可证全文](LICENSE)

第三方代码、对其所作的修改、数据和内嵌图标沿用相应的上游条款及署名。分发与 Spektrafilm 构成 GPLv3 组合作品的版本时，整个组合作品须遵守 GPLv3 的分发要求。

### 第三方源码和数据

- **胶片引擎**保留了 Andrea Volpato 的 Spektrafilm 0.3.4、发行包中的修改，以及按 GPL 第 3 版发布的胶片命令行转换器。Spektrafilm 的上游提交为 `3bb2c2d2801ff68b92019cf1dbcbb133d60832bc`。[引擎源码](engine/source/work/camera_studio_next/vendor/spektrafilm/) · [GPL 许可](engine/source/work/camera_studio_next/vendor/spektrafilm/LICENSE) · [转换器说明](engine/source/work/camera_user_app/deploy/film_isolation/public/README.md)
- **胶片与相纸配置**包含 Andrea Volpato 的 28 份 Spektrafilm profile JSON，依照随包的 CC BY-SA 4.0 条款分发。[配置文件](engine/source/work/camera_studio_next/vendor/spektrafilm/src/spektrafilm/data/profiles/) · [配置数据许可](engine/source/work/camera_studio_next/vendor/spektrafilm/SPEKTRAFILM_LICENSE.txt)
- **深度估计**保留了后端随包使用的 Depth Anything 3 视觉变换器适配文件。该文件保留 Meta Platforms 及关联方的版权声明，采用 Apache-2.0 许可。[适配源码](backend/nested_vendor/depth_anything_3/model/dinov2/vision_transformer.py) · [Apache-2.0 许可](licenses/DA3-Apache-2.0.txt)

- **界面图标**使用了 Lucide 的内嵌 SVG 路径，包括重置图标。图标的 ISC 许可和源自 Feather 的图标所用的 MIT 许可见[第三方图标声明](THIRD-PARTY-NOTICES.txt)。
- **照片与预览素材**的作者、来源和许可按条目记录在[素材清单](reclick-assets/manifest.json)。

完整离线包使用的第三方项目、两套深度模型的固定修订与各自许可可查阅[发行包组件清单](licenses/SOURCES.json)。该清单记录打包时的状态，自有代码在本仓库中的授权以根目录 LICENSE 和本节说明为准。
