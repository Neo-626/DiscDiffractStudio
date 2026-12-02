# Third-party notices · 第三方说明

Disc Diffraction Studio is licensed under the GNU General Public License, version 3 or (at your option)
any later version (`GPL-3.0-or-later`, see [LICENSE](LICENSE)). This file lists the work it is based on and the
third-party components included in the Windows release (`DiscDiffractStudio-*-win-x64.zip`).

## Projects this work is based on

### DiscImageStudio — GPL-3.0-or-later
<https://github.com/JiaFeiMiao-K-Cat/DiscImageStudio>

- `data/efmplus_tables.json`: the EFMPlus main and substitution tables and the SYNC codes of ECMA-267 (DVD-ROM),
  Annex G and Table 4. The values come from DiscImageStudio's
  `src/DvdImageSolver/Encoding/EfmPlusTables.Generated.cs` and `EfmPlusTables.cs`, which that project generates
  directly from the standard; only the standard's data is used.
- `dvdgrating/efmplus.py` re-implements the DSV control of DiscImageStudio's `EfmPlusEncoder.cs` (main and
  substitution streams, the state 1/4 branch, the choice between primary and secondary SYNC codes) to predict what a
  burner writes; `dvdgrating/dvd_chain.py` was cross-checked against its `DvdDataFrameBuilder`.
- Burning (`scripts/burn_iso.ps1`) uses Windows IMAPI2, as DiscImageStudio does.
- The disc geometry (calibration) is read from DiscImageStudio's own files: its user presets
  (`%LOCALAPPDATA%\DiscImageStudio\disc-presets.json`) and its project files (`*.discproj`). Calibrate a disc in
  DiscImageStudio first.
- The scrambler presets, the EDC polynomial, the RS-PC parameters and the ECC block interleaving are those
  published in ECMA-267.

## Included in the Windows release

The release is self-contained: the desktop app is published together with its .NET runtime, and the engine is a
PyInstaller bundle of the Python code and the libraries below.

| Component | Version | License | Source |
|---|---|---|---|
| .NET runtime and Windows Forms | 10.0 | MIT | <https://github.com/dotnet/runtime>, <https://github.com/dotnet/winforms> |
| Python | 3.13 | PSF License 2.0 | <https://www.python.org> |
| PyInstaller (bootloader) | 6.22 | GPL-2.0-or-later with the bootloader exception | <https://pyinstaller.org> |
| NumPy | 2.5 | BSD-3-Clause (and bundled parts under 0BSD, MIT, Zlib, CC0-1.0) | <https://numpy.org> |
| SciPy | 1.18 | BSD-3-Clause | <https://scipy.org> |
| Pillow | 13.0 | MIT-CMU | <https://python-pillow.org> |
| imageio-ffmpeg | 0.8 | BSD-2-Clause | <https://github.com/imageio/imageio-ffmpeg> |
| FFmpeg (essentials build by gyan.dev, bundled with imageio-ffmpeg) | 9.0.2 | GPL-3.0 (built with `--enable-gpl --enable-version3`) | <https://ffmpeg.org>, <https://www.gyan.dev/ffmpeg/builds/> |
| ONNX Runtime (GPU build) | 1.31 | MIT | <https://github.com/microsoft/onnxruntime> |
| CuPy (CUDA 13 build) | 14.2 | MIT | <https://cupy.dev> |
| fastrlock | 0.8 | MIT | <https://github.com/scoder/fastrlock> |
| cuda-pathfinder | 1.9 | Apache-2.0 | <https://github.com/NVIDIA/cuda-python> |
| Protocol Buffers (Python) | 7.36 | BSD-3-Clause | <https://github.com/protocolbuffers/protobuf> |
| FlatBuffers (Python) | 25.12 | Apache-2.0 | <https://github.com/google/flatbuffers> |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause | <https://github.com/pypa/packaging> |

The source code of FFmpeg is available from <https://ffmpeg.org/download.html>; the build configuration is printed
by `ffmpeg -version`. The license texts of these components are included in the release's `licenses/` folder; the
GPL-3.0 text is [LICENSE](LICENSE), and `licenses/apache-2.0.txt` is the Apache-2.0 text that covers FlatBuffers and
cuda-pathfinder. CUDA and cuDNN are not included; users install them on their own computer.

## Models downloaded by the program

These models are not included in the release archive. The program downloads them from this project's Releases page
the first time a feature needs them (`DiscDiffractStudio-models-cutout-*.zip`, `DiscDiffractStudio-models-depth-*.zip`);
each zip includes the models' license texts.

| Model | Used for | License | Source |
|---|---|---|---|
| SAM 2.1 Hiera Large, converted to ONNX (image encoder; prompt encoder and mask decoder) | Paint the figure | Apache-2.0 | Meta AI, <https://github.com/facebookresearch/sam2> |
| InSPyReNet, base checkpoint as distributed with transparent-background, converted to ONNX | Paint the figure | MIT | Taehun Kim, <https://github.com/plemeri/InSPyReNet>, <https://github.com/plemeri/transparent-background> |
| Depth Anything V2 Small, ONNX | Stereo from one photo | Apache-2.0 | Lihe Yang et al., <https://github.com/DepthAnything/Depth-Anything-V2>; ONNX: <https://huggingface.co/onnx-community/depth-anything-v2-small> |

## Images

The repository contains no third-party images; the screenshots in `docs/` show a demo project whose pictures were
made specifically for it.
