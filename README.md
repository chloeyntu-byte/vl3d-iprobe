# Iprobe

Which wire or via carries more than its layer allows, with the currents of my testbench? Iprobe is a plugin for
[Layout 3D Viewer](https://github.com/chloeyntu-byte/layout-3d-viewer), with a command line and a Python package behind it. **A fast estimate for layout
iteration, not an electromigration sign-off.** It knows no process, layer or cell by name.

![The whole layout coloured by share of the current limit with the worst places labelled, the verdict in the panel and a table of all nets below](docs/screenshots/all-nets.webp)

[中文说明](#中文说明) · [The VL3D suite](#part-of-the-vl3d-suite) · [Method, limits, viewer mode](docs/IPROBE.md) · [Simulation set-up](docs/IPROBE_SIM.md)

* Takes your testbench, saves the current at every device terminal, runs one short transient (Spectre), and finds the place of every
  device in the layout. Any circuit works; a waveform file or an existing netlist does, too. The panel says how much of the simulated
  current found its place, and why the rest did not.
* Current density of every routed segment with its own width, and current per via cut, compared with the average, rms and
  peak limits of its layer. A table of all nets by worst ratio, the whole layout or one net coloured by share of
  the limit, the currents at any instant of the simulation, a report (CSV, JSON, HTML).

**Input**: a layout and simulated currents; without them the density for 1 A between two points. **Limits**: the built-in
current limits are **a generic estimate from material and self-heating**; replace them with your PDK's in the Technology window. The split between
parallel paths is resistive; metal inside devices is not analysed. Not an electromigration sign-off. See
[IPROBE.md](docs/IPROBE.md) ([in the viewer](docs/IPROBE.md#7-in-the-viewer)) and [IPROBE_SIM.md](docs/IPROBE_SIM.md).

| | |
|---|---|
| ![One net at one instant: direction arrows, the most loaded via array labelled, a time slider with the current waveform, and the table of via cuts](docs/screenshots/one-net.webp) | ![A testbench is running: four stages in the panel, and a row with 50 % progress in the lower right of the picture](docs/screenshots/testbench.webp) |
| **One net**: segments, via cuts, and any instant of the simulation | **Your testbench**: netlist, simulation and mapping with their progress |

The pictures show the example "LC oscillator with currents" that comes with this plugin (*Examples* menu), a fictional layout. The testbench picture was taken with a stand-in for the simulator.

## Part of the VL3D suite

![Layout 3D Viewer is the engine; RCprobe, Iprobe and EMprobe add analysis to it; RCprobe and Iprobe share the Python backend probecore; EMprobe runs in the browser only](docs/suite.svg)

| Repository | What it is |
|---|---|
| [layout-3d-viewer](https://github.com/chloeyntu-byte/layout-3d-viewer) | the engine: opens, searches, cuts and draws the layout. Every plugin needs it |
| [vl3d-rcprobe](https://github.com/chloeyntu-byte/vl3d-rcprobe) | RCprobe: how much R and C a net has, to what, and where it comes from |
| [vl3d-iprobe](https://github.com/chloeyntu-byte/vl3d-iprobe) | Iprobe: which wire or via carries more than its layer allows, with simulated currents |
| [vl3d-emprobe](https://github.com/chloeyntu-byte/vl3d-emprobe) | EMprobe: how far the field of a coil reaches, and how much of a line carries current |
| [vl3d-probecore](https://github.com/chloeyntu-byte/vl3d-probecore) | the Python backend RCprobe and Iprobe share; the viewer starts it when it is needed |

* **Only Iprobe**: you need the viewer, probecore and this repository. The commands under [Install](#install) set up all of it.
* **All three plugins**: [one block of commands](https://github.com/chloeyntu-byte/vl3d-probecore#everything-at-once) in the README of probecore.

## Install

Needed: Linux with git, Node.js 18 or later and Python 3.6 or later. The commands put [Layout 3D Viewer](https://github.com/chloeyntu-byte/layout-3d-viewer) (1.3.0 or later) and a
Python environment of its own into the current folder and start the viewer. Paste them into `bash` (type `bash` first if you use csh or tcsh); leave out the
`git clone` line and set `VL3D` to your `bin/vl3d` if you have the viewer already.

<!-- check: web iprobe -->
```bash
git clone https://github.com/chloeyntu-byte/layout-3d-viewer
VL3D=$PWD/layout-3d-viewer/bin/vl3d
# a Python environment for the viewer and its plugins; any python3 from 3.6 on
python3 -m venv vl3d-python
PY=$PWD/vl3d-python/bin/python
$PY -m pip install --upgrade pip
$PY -m pip install --only-binary :all: numpy scipy "gdstk<1" ijson
$PY -m pip install git+https://github.com/chloeyntu-byte/vl3d-probecore git+https://github.com/chloeyntu-byte/vl3d-iprobe
$VL3D plugins add "$($PY -m probecore plugins)"
# remember this Python, then start
$VL3D setup --python $PY --write
$VL3D web
```

* Later, start it with `layout-3d-viewer/bin/vl3d web`. In a new terminal `PY` is `$PWD/vl3d-python/bin/python` again.
* `--only-binary :all:` keeps pip from compiling numpy, which fails on CentOS 7 and other systems with an old compiler.
* **scipy** is optional: without it the largest supply nets take longer, usually a second or two. RCprobe, if you add it, then gives the reason instead of a resistance for nets with a mesh of more than 120 000 cells. **gdstk** and **ijson** are for the viewer: it opens GDSII and OASIS files and traces connections with them.
* To add RCprobe, `$PY -m pip install git+https://github.com/chloeyntu-byte/vl3d-rcprobe`: it shows up by itself, and both share one backend process and one index of the layout.
* To update, repeat the line with `git+…` with `--upgrade --force-reinstall --no-deps`, and `git pull` in the viewer's folder.
* Something wrong? `$VL3D plugins doctor` checks the plugin and starts the backend once, `$PY -m probecore doctor` checks the Python side.

Open a layout and choose **Analysis ▾ → Iprobe**. Running your testbench needs Spectre, and Virtuoso to netlist a cellview; how they are found is in
[IPROBE_SIM.md](docs/IPROBE_SIM.md#tool-set-up). A waveform file needs neither.

### Without internet access

On a computer with internet access, and with the same operating system and Python version:

<!-- check: collect iprobe -->
```bash
mkdir vl3d-offline && cd vl3d-offline
git clone https://github.com/chloeyntu-byte/layout-3d-viewer
python3 -m venv collect
PY=$PWD/collect/bin/python
$PY -m pip install --upgrade pip
$PY -m pip download --only-binary :all: -d wheels pip numpy scipy "gdstk<1" ijson
$PY -m pip wheel --no-deps -w wheels git+https://github.com/chloeyntu-byte/vl3d-probecore git+https://github.com/chloeyntu-byte/vl3d-iprobe
rm -rf collect
```

Copy the folder `vl3d-offline` over. There, in the folder that holds it:

<!-- check: offline iprobe -->
```bash
cd vl3d-offline
VL3D=$PWD/layout-3d-viewer/bin/vl3d
python3 -m venv vl3d-python
PY=$PWD/vl3d-python/bin/python
$PY -m pip install --no-index --find-links wheels --upgrade pip
$PY -m pip install --no-index --find-links wheels numpy scipy "gdstk<1" ijson
$PY -m pip install --no-index --find-links wheels vl3d-iprobe
$VL3D plugins add "$($PY -m probecore plugins)"
$VL3D setup --python $PY --write
$VL3D web
```

If you only have the source archives from the Releases pages of [vl3d-probecore](https://github.com/chloeyntu-byte/vl3d-probecore/releases) and [vl3d-iprobe](https://github.com/chloeyntu-byte/vl3d-iprobe/releases), unpack them and
install them with `$PY -m pip install --no-index --no-build-isolation ./vl3d-probecore-0.1.1 ./vl3d-iprobe-0.1.1`, into a Python that already has the
other packages, setuptools and wheel.

## Without the viewer

With the Python from above (`$PY`): a fictional oscillator with its currents, and the table of its nets.

<!-- check: run iprobe -->
```bash
$PY -m iprobe demo iprobe-demo
$PY -m iprobe table iprobe-demo/layout.json --tech iprobe-demo/tech.json --waveforms iprobe-demo/waveforms
```

## Files

| `web/` | |
|---|---|
| `plugin.js`, `iprobe.js` | registration; the mode |
| `session.js` | state of the mode, requests, reactions to the viewer |
| `panel.js`, `tables.js`, `view.js`, `iprobe.css` | inspector panel, dock, 3D view |
| `core/` | rules without DOM: source states, requests, results to rows and colours, default drive, resume |
| `host.js` | the request that opens the layout on the shared backend, selection, picking |

`iprobe/` is the Python side: placement, currents, limits, reports; `iprobe/sim/` runs the simulation.

## Tests

```bash
$PY -m pip install --no-deps -e .                                # in a clone of this repository
PYTHON=$PY VL3D_ROOT=/path/to/layout-3d-viewer tests/run_all.sh
VL3D_VIEWER=/path/to/layout-3d-viewer VL3D_PYTHON=$PY node tests/browser.test.mjs
```

The browser test needs Chromium (`CHROMIUM_BIN`) and playwright-core (`PLAYWRIGHT_CORE`, its directory). The tests that need several plugins at once are in
[vl3d-probecore](https://github.com/chloeyntu-byte/vl3d-probecore#development).

It runs the whole path on a fictional oscillator with stand-in design tools; no licence is needed.

## 中文说明

Iprobe 是 Layout 3D Viewer 的电流与可靠性插件，也可以当命令行工具用：按你的 TB 仿真出来的电流，看哪段线、哪组过孔超了本层限值。
**结果是用于版图迭代的快速估算，不能代替电迁移签核。** 代码里不认任何工艺、层名或单元名。

* 用你的 TB 生成网表，保存每个器件端子的电流，跑一次短瞬态（Spectre），再把器件对应到版图上。任何电路都可以；也接受现成的波形文件或网表。
* 每段走线按自己的线宽算电流密度，过孔按每个 cut 算电流，分别与本层的平均、RMS、峰值限值比较；给出全部 net 的最差比值表、三维着色与箭头、报告。

没有仿真数据时，按两点之间 1 A 给密度。**内置限值是按材料和自热做的通用估计**，请在 Technology 窗口换成 PDK 的数值。并联支路按电阻分流，
器件内部的金属不分析，不能代替电迁移签核。见 [IPROBE.md](docs/IPROBE.md)、[IPROBE_SIM.md](docs/IPROBE_SIM.md)。

| | |
|---|---|
| ![一条 net 的某一时刻：方向箭头、负载最重的过孔阵列、带电流波形的时间滑条、过孔表](docs/screenshots/one-net.webp) | ![TB 正在运行：面板里四个阶段，画面右下角一行显示 50% 进度](docs/screenshots/testbench.webp) |
| **单条 net**：每段走线、每组过孔，以及仿真中任一时刻 | **跑你的 TB**：出网表、仿真、对应到版图，都有进度 |

图里用的是 本插件自带（*Examples* 菜单里）的虚构版图 “LC oscillator with currents”。跑 TB 的那张图用的是替身仿真器。

### 在 VL3D 体系里的位置

![Layout 3D Viewer 是引擎，RCprobe、Iprobe、EMprobe 三个插件往上加分析功能；RCprobe 和 Iprobe 共用 Python 后端 probecore，EMprobe 只在浏览器里运行](docs/suite.svg)

| 仓库 | 是什么 |
|---|---|
| [layout-3d-viewer](https://github.com/chloeyntu-byte/layout-3d-viewer) | 引擎：打开、查找、剖切、显示版图，每个插件都需要它 |
| [vl3d-rcprobe](https://github.com/chloeyntu-byte/vl3d-rcprobe) | RCprobe：一条 net 有多少 R 和 C，对谁，来自哪里 |
| [vl3d-iprobe](https://github.com/chloeyntu-byte/vl3d-iprobe) | Iprobe：按仿真电流，哪段线、哪组过孔超过本层限值 |
| [vl3d-emprobe](https://github.com/chloeyntu-byte/vl3d-emprobe) | EMprobe：线圈的磁场影响到多远，线宽里有多少在导电 |
| [vl3d-probecore](https://github.com/chloeyntu-byte/vl3d-probecore) | RCprobe 和 Iprobe 共用的 Python 后端，用到时由查看器启动 |

* **只用 Iprobe**：需要查看器、probecore 和本仓库，下面“安装”里的命令会一起装好。
* **三个插件都装**：用 probecore 的 README 里的[一段命令](https://github.com/chloeyntu-byte/vl3d-probecore#everything-at-once)。

### 安装

需要 Linux、git、Node.js 18 以上、Python 3.6 以上。下面的命令把 [Layout 3D Viewer](https://github.com/chloeyntu-byte/layout-3d-viewer)（1.3.0 或更新）和一个独立的 Python 环境装在当前目录里，
然后启动查看器。整段粘贴到 `bash` 里执行（平时用 csh / tcsh 的先输入 `bash`）；已经有查看器的，去掉 `git clone` 那一行，把 `VL3D` 指到自己的 `bin/vl3d`。

<!-- check: web iprobe -->
```bash
git clone https://github.com/chloeyntu-byte/layout-3d-viewer
VL3D=$PWD/layout-3d-viewer/bin/vl3d
# a Python environment for the viewer and its plugins; any python3 from 3.6 on
python3 -m venv vl3d-python
PY=$PWD/vl3d-python/bin/python
$PY -m pip install --upgrade pip
$PY -m pip install --only-binary :all: numpy scipy "gdstk<1" ijson
$PY -m pip install git+https://github.com/chloeyntu-byte/vl3d-probecore git+https://github.com/chloeyntu-byte/vl3d-iprobe
$VL3D plugins add "$($PY -m probecore plugins)"
# remember this Python, then start
$VL3D setup --python $PY --write
$VL3D web
```

* 以后启动：`layout-3d-viewer/bin/vl3d web`。新开的终端里要重新设 `PY=$PWD/vl3d-python/bin/python`。
* `--only-binary :all:` 让 pip 不去编译 numpy；CentOS 7 这类编译器旧的系统上，编译会失败。
* **scipy** 可以不装，最大的电源 net 会慢一些，通常多花一两秒。加装 RCprobe 的话，它对特别大的 net（电阻网格超过 12 万个单元）不给电阻，只写原因。
  **gdstk** 和 **ijson** 是给查看器用的：打开 GDSII / OASIS、追踪连接都要它们。
* 以后加装 RCprobe：`$PY -m pip install git+https://github.com/chloeyntu-byte/vl3d-rcprobe`，装完自动出现；两个插件共用一个后端进程和一份版图索引。
* 更新：把带 `git+…` 的那一行加上 `--upgrade --force-reinstall --no-deps` 再执行一次，并在查看器目录里 `git pull`。
* 出问题先跑 `$VL3D plugins doctor`（查插件并试启动后端）和 `$PY -m probecore doctor`（查 Python 环境）。

打开版图，选 **Analysis ▾ → Iprobe**。跑 TB 需要 Spectre，从原理图出网表还需要 Virtuoso，设置见 [IPROBE_SIM.md](docs/IPROBE_SIM.md)；只读波形文件时都不需要。

**不能联网的机器**：先在一台能联网、操作系统和 Python 版本都相同的机器上执行：

<!-- check: collect iprobe -->
```bash
mkdir vl3d-offline && cd vl3d-offline
git clone https://github.com/chloeyntu-byte/layout-3d-viewer
python3 -m venv collect
PY=$PWD/collect/bin/python
$PY -m pip install --upgrade pip
$PY -m pip download --only-binary :all: -d wheels pip numpy scipy "gdstk<1" ijson
$PY -m pip wheel --no-deps -w wheels git+https://github.com/chloeyntu-byte/vl3d-probecore git+https://github.com/chloeyntu-byte/vl3d-iprobe
rm -rf collect
```

把 `vl3d-offline` 整个目录拷过去，在放它的那个目录里执行：

<!-- check: offline iprobe -->
```bash
cd vl3d-offline
VL3D=$PWD/layout-3d-viewer/bin/vl3d
python3 -m venv vl3d-python
PY=$PWD/vl3d-python/bin/python
$PY -m pip install --no-index --find-links wheels --upgrade pip
$PY -m pip install --no-index --find-links wheels numpy scipy "gdstk<1" ijson
$PY -m pip install --no-index --find-links wheels vl3d-iprobe
$VL3D plugins add "$($PY -m probecore plugins)"
$VL3D setup --python $PY --write
$VL3D web
```

手上只有 [vl3d-probecore](https://github.com/chloeyntu-byte/vl3d-probecore/releases) 和 [vl3d-iprobe](https://github.com/chloeyntu-byte/vl3d-iprobe/releases) 的 Releases 源码压缩包时，解压后用
`$PY -m pip install --no-index --no-build-isolation ./vl3d-probecore-0.1.1 ./vl3d-iprobe-0.1.1` 安装；那个 Python 里要已经有上面其他的包、setuptools 和 wheel。

## License

MIT
