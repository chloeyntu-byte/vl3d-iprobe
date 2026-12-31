# Iprobe: simulated currents on the layout

Iprobe takes the terminal currents of a transient simulation (`vl3d.waveforms.v1`), finds the place of every
device in the layout, distributes the currents over the metal and compares the density of each routed segment
with the limits of its layer. It is a layout-iteration tool: a net takes a fraction of a second, all nets of a
200 000-shape block a few seconds. It is **not** an electromigration sign-off.

```bash
python -m iprobe demo /tmp/demo                                     # a fictional oscillator to try it on
python -m iprobe table  layout.json --tech tech.json --waveforms waves/
python -m iprobe net    layout.json --tech tech.json --waveforms waves/ --net OUTP --metric rms
python -m iprobe export layout.json --tech tech.json --waveforms waves/ --format html -o report.html
python -m iprobe map    layout.json --tech tech.json --waveforms waves/ --template -o map.json
```

```python
from iprobe import api
probe = api.open_probe('layout.json', tech='tech.json', waveforms='waves/')
probe.coverage                                  # share of the simulated current that has a place
probe.net('OUTP', metric='rms')['runs'][0]      # the most loaded segment
probe.table()['rows'][:10]                      # worst ratio per net
```

In the viewer: section 7. Modules: `waveforms` (reader), `names` / `xref` / `map` (correspondence), `connect` (circuit nodes), `mesh` /
`runs` / `currents` (distribution), `limits`, `reliability` (densities, tables), `report`, `pack` (routes),
`overview` (the live table, heat map, waveform and excitation document the viewer asks for), `simjob` / `simworker`
(simulations started from the viewer), `variants` (results kept over a changed layout or edited conductivities), `synthetic` and `example` (test data).

## 1. From schematic to layout

The unit is the pair **(instance, net)**: what an instance exchanges with a net enters the net's conductor
where the instance's own geometry touches it. Terminal names are evidence, not a requirement.

**Instances**, first hit wins:

1. a user map (`--map`): JSON `{"instances": {"GM/MN1": "TOP/GM/MN1", …}, "nets": {…}}` (rows
   `{schematic, layout}` work too; one schematic device may list several layout instances) or a two-column text
   table. `"wire": [path]` / `"device": [path]` override how an instance is treated. `iprobe map --template`
   writes one to edit.
2. an LVS cross reference (`--lvs`): the per-cell instance file of a hierarchical LVS run (`.ixf`, lines
   `<id> <layout name>(x,y) <id> <source name>` under `% <layout cell> …` headers). Devices are found by *position*,
   so this also works for GDS/OASIS imports, which carry no instance names. The rule file writes it with
   `MASK SVDB DIRECTORY "svdb" QUERY IXF NXF`; no extraction is needed. Transistors drawn as plain polygons (standard cells,
   flattened streams) are found too: where a position is a gate (poly over diffusion) outside any device instance, that
   gate is the device, source and drain are the diffusion edges beside it, and the wiring of the cell is analysed like any
   other. This needs poly, diffusion and contacts in the technology. The names of the LVS source and of the simulation
   netlist may differ level by level in element letters, bus spelling and copies (`XCU`, `XCU__2`, … of a `CU` with `m`).
3. names: case, `/` `.` `|` separators, `<3>` `[3]` `(3)` `_3` bus bits, the element letter a netlister adds
   (`XMN1` = `MN1`), and suffixes of drawn copies (`MN1.1`, `MN1.2`, `MN1_2`, `MN1==2` all belong to `MN1`).
   Extra hierarchy on either side is allowed; two equally good candidates are reported as ambiguous, not guessed.

A schematic device without a layout instance of its own lands on the closest enclosing block that has one and in
which nothing else was matched (the elements of a coil model → the coil). A device without geometry that links
two names of one conductor is recognised as such. Terminals the record marks `implicit` (current that leaves a model
through a global net) have no place by definition and are not counted. Ideal capacitors, resistors and inductors of the
netlist without a counterpart (usually wiring parasitics that were written back) are named as such; `coverage.idealRmsA` is
their share.

**Roles.** The inside of a matched device is not part of the analysed wiring. A device that *is* metal between
its terminals (an inductor) is wire: its metal stays in the conductor, and its simulated current is not injected
because Kirchhoff's law gives it to the metal. The body of a resistor separates its two nets.

**Nets**: by name; else by the pins of the devices, by names drawn in the cell, and by which piece of metal
all devices of the net touch, eliminating step by step. Several schematic nets may share one piece of metal
(both ends of a coil); if a device has two terminals on such a piece, its contacts are told apart by the
unconnected parts of its interior. A block with `m = 2` that is drawn twice has its internal nets twice: pieces that meet
the same pins of the same multiplied devices are the same net, and its current splits over them.

Everything that fails has a reason in `map.unmatched` (`schematic`, `terminals`, `nets`, `layout`). The number
to look at is `coverage.currentRmsFraction`. Bulk and well terminals often have no metal contact inside the
device; they are listed under `terminals`.

## 2. Currents

The conductor of a net is meshed into rectangles (`mesh.py`), cuts are grouped into small arrays, each array one
node between the two layers. Every (device, net) pair is a source node tied to all its contacts through
conductances proportional to contact area, so the current of a multi-finger or multiplied device splits by contact
area. Pins of the design are sources of the same kind, with the port currents of the waveform file. A port whose
pin is missing in the layout enters over the top metal of its net; the result says so.

The network is linear, so every cut through the metal is a fixed combination of the sources:
`I_cut(t) = A · I_source(t)`. The source waveforms are first reduced to their independent shapes (principal
components, 0.1 % rms error per source), one solve per shape gives `A` in that basis, the factorisation is done once.
Then avg = `A·mean`, rms from the covariance matrix, peak from the product with the shapes, and any instant is one
matrix-vector product.

A resistive network needs balanced sources. What is missing in a connected piece (a device that was not found,
rounding) is spread over its sources in proportion to their rms and reported as `imbalance`; above 5 % the result
carries a note. With balanced sources the choice of the reference node does not matter.

## 3. Segments and densities

The metal is divided into straight runs of constant width. The width is the shorter of the horizontal and vertical
chord of the merged shapes; a 45° strip gets its true width from the shift between its steps. Runs end where the
width changes, at corners and junctions. Every run is cut by *sections* across its full width; the run's value is that of
its most loaded section, for avg, rms and peak separately. The current of a section is the net current through the
whole cross-section, so no run carries more than the sources of the net deliver, and where cuts land halfway along a wire
the run shows what flows past them, not a local maximum:

    J = I / (w · t)        w: width of this run, t: thickness of the layer        [mA/um²]

Cuts are judged by the current per cut of their array. A pad or plate (`kind: plate`) is
cut in both directions, each with its own current and width; the denser one is listed. Junctions are wider than what feeds them and are not judged. `crowding` is the ratio of the peak to
the mean density across a run; it is information, not a violation.

## 4. Limits

`tech.layers[].limits` (`vl3d.tech.v1`): `jAvgMaPerUm2`, `jRmsMaPerUm2`, `jPeakMaPerUm2` for metals,
`iAvgMaPerCut`, `iRmsMaPerCut`, `iPeakMaPerCut` for cuts. Sources in order: the request (`tech`), the technology file of the
session, the defaults. A layer that sets some limits is compared for those only; the others show a density
without a ratio. Changing limits never triggers a new solve.

**The defaults are a generic estimate from material, thickness and self-heating, not the rules of a process.** Enter your PDK's
values before sign-off. They are marked `limitsSource: "default"` everywhere, and are the numbers the viewer's *Technology*
window shows for the same layer:

```
rms   J² = ΔT · k · (1/h + 0.88/w) / (ρ · t)       steady self-heating of a line of width w and thickness t
peak  J² = C · ΔT / (ρ · τ)                         one pulse of length τ, no heat leaves the metal; never below rms
ρ = ρ20 · (1 + α · (T + ΔT − 20 °C))
```

t is the thickness of the layer, h the height of its bottom above the substrate. One limit per layer: that of a line of the
reference width. The assumptions can be set in `tech.assumptions`, on the command line with `--limits` and a file such as
`{"assumptions": {"temperatureRiseK": 5}}`:

| Assumption | Default |
|---|---|
| `temperatureRiseK` ΔT, allowed self-heating | 10 |
| `operatingTemperatureC` T, of the chip | 105 |
| `dielectricWPerMK` k, oxide under the wires (low-k 0.2 to 0.6) | 1.1 |
| `referenceWidthUm` w | 10 |
| `pulseNs` τ | 100 |

Average limits (electromigration) depend on the material only and are orders of magnitude from a public specification
(MIL-PRF-38535F, A.3.5.5): Cu 10, Al 5, Au 6, W 5 mA/µm². Examples:

| mA/µm² | t, µm | h, µm | avg | rms | peak |
|---|---|---|---|---|---|
| copper, lowest routing | 0.2 | 0.8 | 10 | 56 | 121 |
| copper, upper routing | 0.4 | 3.1 | 10 | 22 | 121 |
| copper, thick top | 3 | 6 | 10 | 6.3 | 121 |
| aluminium, thick top | 2 | 5 | 5 | 6.4 | 79 |

Vias and contacts: density per µm² of cut area. The average is that of the metal above; rms and peak use the formulas with the fill
material at three times its bulk resistivity (liner, interfaces) in an array that is one quarter cut.

The rms limit goes with √ΔT, √k and roughly 1/√(t·h); with a low-k dielectric of 0.3 W/(m·K) it is half as high. Lines wider than the
reference get a limit up to a quarter too high on thick top metal, narrow ones one that is too strict. Not included: lifetime (activation energy, short
lines, temperature dependence of the average limit), heat from neighbouring lines and devices, and the smaller effective
cross-section of thick metal at high frequency (the currents here are split by resistance only). Sources and a comparison with published
numbers: the viewer's `docs/EXTENSION_API.md`, "Default limits".

Without a `material` a metal is taken as aluminium when its name says so (`AL…`, `AP…`, `RDL`). The other metals are judged together, because thin copper lines conduct no better than aluminium:
they are aluminium only when the technology gives conductivities, all of them (for the widest line where it has a table over width) are below
3.8×10⁷ S/m, and at least one of these metals is 0.25 µm thick or more. Otherwise, also without any data, they are copper; a cut is taken as
tungsten in a contact or under a metal other than copper, else copper. Both are marked `assumed`.

## 5. Routes

Pack `iprobe` of the shared service (`python -m probecore.serve`); request bodies are JSON
with the `sessionId` of `POST /session`. Keep `tech` with limits in these requests, not in the session: limits do not change
the geometry, and the session is shared between plugins.

| Route | Request | Answer |
|---|---|---|
| `POST /iprobe/open` | `session` | opens the layout: `sessionId` |
| `POST /iprobe/load` | `waveforms` (path or inline header with `matrix.values`), `map?`, `lvs?` ([paths]), `tech?` | map, coverage, Kirchhoff check |
| `POST /iprobe/net` | `net` \| `indices`, `metric` avg/rms/peak, `timeS?`, `tech?`, `valuesOnly?`, `maxRuns?`, `maxArrows?`, `topN?`, `row?`, `terminals?`, `orTerminals?` | see below; `row`: also the net's row of the table; `orTerminals`: used when `terminals` are not on the wiring (`usedOther`); `session`, `record`: the bodies of `POST /session` and `/load`, to open the layout and place the currents in the same request (the answer then has `sessionId` and `load`) |
| `POST /iprobe/table` | `sort?`, `filter?` {text, minRatio, overOnly, layer, state}, `page?`, `pageSize?`, `tech?`, `wait?` | one row per net: `worst` {avg, rms, peak}, `worstRun`, `worstCut`, `worstRatio`, `margin`, `over` (number of runs and cut arrays over a limit), `maxA`, `jMaxMaPerUm2`, `imbalance`; `state: pending` rows fill in while the background `job` runs; `complete` |
| `GET /iprobe/export` | `?sessionId=&format=csv\|json\|html` (POST to add `tech`) | report; the HTML is one self-contained file |
| `POST /iprobe/map` | `template?` | full map, or a map file to edit |
| `POST /iprobe/limits`, `/tech` | `tech?` | limits in use; `/tech` keeps them for later requests |
| `GET /iprobe/status` | `?sessionId=` | what is loaded |
| `POST /iprobe/overview` | `tech?`, `after?` | the table for a live view (`stop: true` ends the pass over the nets, `progress` says how far it is): with `after = 0` every `nets` entry (unit, name, block) and the finished `rows`; with `after = n` only the rows finished since; `done`, `total`, `complete`; `recalled`, how many rows an earlier session already had; at the end `hotspots`, the most loaded places (what lies within 2 µm on one net is one place) |
| `POST /iprobe/heatmap` | `metric` worst/avg/rms/peak, `tech?` | `maps` {`shapeIndices`, `limitRatio`} over all solved nets |
| `POST /iprobe/connected` | `indices` | `shapeIndices`: all shapes of the pieces of metal these belong to, coils included; `direct`: the given shapes are metal themselves; `ends`: the two device contacts farthest apart. Needs no waveforms |
| `POST /iprobe/trace` | `net` \| `indices`, `run?` \| `cut?` (numbers from the net result) | current over the window at one segment or cut array; default: the most loaded segment |
| `POST /iprobe/excitation` | | the terminal currents as `vl3d.excitation.v2`: one terminal per pin and per (device, net) contact, `+` into the metal, `currentA` / `phaseDeg` at the fundamental; coil ends with `role: "through"` |
| `GET /iprobe/sim` | `?layoutPath=&sourceFile=` | which tools this machine has, a `cds.lib` near the layout, recent runs, currents beside the layout or beside `sourceFile`, the file it is a copy of |
| `POST /iprobe/sim` | `tb` + `cdsLib` \| `netlist` (+ `result` to convert only), `dut?`, `stop?`, `periods?`, `accurate?`, `test?`, `corner?`, `variables?`, `models?`, `sessionId?`, `map?`, `lvs?` | 202 with the job |
| `GET`, `DELETE /iprobe/sim/<job>` | | `state`, `stages`, `fraction` of the transient, `log`, `error`, at the end `waveforms`, `summary`, `load`; cancel |

`iprobe.result.v1` for a net: `maps` {`shapeIndices`, `densityMaPerUm2`, `limitRatio`} with exactly one value per
shape of the conductor (the worst run it belongs to; cuts: current per cut over cut area); `runs` {layer, kind, widthUm,
lengthUm, thicknessUm, from, to, at, currentA, avgA (signed), rmsA, peakA, jMaPerUm2 {avg, rms, peak}, ratio {…},
crowding}; `vias` {layer, cuts, currentA, perCutMa, limitMaPerCut, ratio, dz, at}; `arrows` {at, dir, magnitudeA};
`worst`; `sources`; `limits`; `imbalance`; `notes`; `approximations`.

With `timeS` the values are those of that instant, compared with the peak limit. `valuesOnly: true` returns only `maps`,
in milliseconds once the net is solved: made for a time slider.

`arrowMeaning`: `dc` — direction of the average current; `instant` — direction at `timeS`; `in-phase` — for rms and peak an
alternating current has no direction, so arrows show the sense relative to the dominant in-phase component of the net: all
of them reverse together every half period.

`vias[].cut` and `runs[].run` are the handles `/iprobe/trace` takes. Without a waveform file, `/iprobe/net` takes `terminals` (two or more of `{pin | shapeIndex | at, currentA?, currentAvgA?,
currentRmsA?, phaseDeg?}`). Without currents, 1 A enters at the first and leaves at the second; no ratios are given then. The answer carries
`lossW` and, for two terminals, `resistanceOhm` (metal and cuts between them).

Any `POST` may bring `session` (the body of `POST /session`) in place of `sessionId`, and `record` (that of `/load`): one request then
opens the layout, places the currents and answers.

**Progress.** A request with `task: "<any text>"` can be followed with `GET /iprobe/progress/<the same text>`: `stage` (`index`, `read`,
`map`, `mesh`, `solve`, `nets`, `colour`, `write`), `elapsedS`, `stageS`, and where the amount of work is known `done`, `total`,
`fraction`. A simulation job has its `stages`, `fraction` of the transient (from the simulator's log), and a message. `etaS` is
there only when the speed so far allows it: not in the first moments, not for the last ones, not while the speed changes, and not when nets much
larger than all before them are still to come. Nothing else is estimated.

`electrical` (every request but `load`) is a `vl3d.tech.v1` document with conductivities, sheet resistances or resistances per cut
that differ from the session's technology. They change how parallel paths share the current: nets on such a layer are
solved again, the others keep their results.

Shape `indices` may be pin or label figures; the metal of that layer below them is meant.

Codes: `IPR-E1001` waveform file, `IPR-E1002` map or cross-reference file, `IPR-E4001` bad request, `IPR-E4009` no waveforms
loaded, or a simulation already runs, `IPR-E4100` a simulation failed (`message` is the line of the tool's log that says why, `detail` how it ended); `RCP-E…` from the core.

## 6. What is left out

* The split between parallel paths is resistive. At radio frequencies inductance changes the split between parallel branches, and
  skin and proximity effects push current to the edges of wide lines; the local density there is higher than `J`. In a conductor
  without parallel paths (most coils) the segment current itself is exact.
* Metal inside devices is not analysed.
* The current that a long wire loses to its own capacitance is not in the simulation unless the netlist has it.
* No temperature, no Blech length, no waveform-dependent recovery: limits are compared as given.
* Net-level results on nets with a large `imbalance` are indicative only.

## 7. In the viewer

The plugin adds the mode **Iprobe: current density & reliability** under *Analysis* (viewer 1.3.0 or later). Nothing is
imported or started before it is chosen. The panel reads from top to bottom: where the currents come from, how much of them
has a place in the layout, the verdict over all nets, the net on show, time.

### Where the currents come from

| Source | You give | What happens |
|---|---|---|
| **Testbench** | library, cell, `cds.lib`; the instance that is the layout when there are several candidates | netlist, one transient, conversion, mapping. Needs Virtuoso and Spectre on the server; the panel says so before you start |
| **Waveforms** | the path of a `vl3d.waveforms.v1` file or directory on the server | mapping only |
| *next to the layout* | nothing: `<layout>.waves/` or `<layout>.waves.npz` beside the layout file (`waveforms/` beside a `layout.json`) is offered with one button. The viewer has to know where the file is: load it by its path, a file chosen in the browser has none | as with **Waveforms** |
| **Netlist** | your own Spectre netlist (and, under *More options*, an existing result to convert instead of simulating) | as above without the netlister |

The four stages show their time, the transient its progress; *Log* follows the tool's log file; *Cancel* stops the tool and
removes the run. The run goes on, with its line in the viewer's task area, when the mode is switched
off; its result is there when the mode is on again. A failure shows the line of the tool's log that says why (a missing licence, an undefined model), the rest under
*Details*, and leaves the record that was loaded before in place. One simulation
runs at a time; leaving the mode or reloading the page does not stop it, and the panel picks it up again. *Accurate* means
`errpreset=conservative method=gear2only` (see [IPROBE_SIM.md](IPROBE_SIM.md#what-is-simulated)). *Samples per period* (128, under *More options*) decides how
narrow a peak can be and still be seen: when the samples miss 10 % or more of a peak the simulator saw, the card says so. The fields of a testbench belong
to the layout; another layout starts with its own.

Set-up of the tools: [IPROBE_SIM.md](IPROBE_SIM.md#tool-set-up); `python -m iprobe doctor` says whether the simulator and the
netlister are found, through the environment script when there is one. In addition:

| Environment | Settings file | Meaning |
|---|---|---|
| `IPROBE_RUNS` | `runs` | directory of the runs (default `~/.cache/iprobe/runs`). Each holds the netlist, deck, logs and `waves/`; the raw result is deleted. The newest 20 are kept, so copy a record you want to keep |
| `IPROBE_CDS_LIB` | `cdsLib` | `cds.lib` offered by default; else the nearest one above the layout file |

**No simulation loaded** is a working state, marked *default drive*: a selected net, coil module or piece of metal shows its density
for 1 A between the ends of its coil (`api.passives`), else between its farthest pins, else between the device contacts farthest
apart, or between two points you pick, or for the viewer's excitation document when that has currents on the net. The resistance between the two places is shown. Type a current to compare with the limits.

### What is placed

The card names the window, the fundamental, the size of the circuit, whether the simulated currents balance (Kirchhoff) and
whether the circuit had settled. The bar is `coverage.currentRmsFraction`. *n without a place* lists devices, contacts and nets
that were not found, with the reason, and takes a map file or an LVS cross reference; *Save map to edit* writes what was found.
Contacts without metal (bulk, wells) are normal.

*Layer data* says where thicknesses and conductivities come from: the layer profile the layout was opened with, else the stack the
viewer shows, with what is entered or imported in the viewer's *Technology* window laid over it, unless you name a technology file here (kept per technology in this browser; RCprobe uses it, too, on the same page). A density needs a real thickness: as long as a metal
only has the height it is drawn with, the panel names it and leads to the window. Current per cut does not depend on it. Values, also resistances over the line width, are used at once;
roles of layers and what a via connects make the layout be indexed again.

### The verdict

Three numbers: nets over a limit, the worst share of any limit and which one (click: go there), share of the current placed. From ten times the limit on a
share is a multiple (`42×`). When no net could be judged there is no verdict, and *Review map* leads to what was not found. The dock lists every
net with its average, rms and peak as shares of the limits, the worst segment (layer, width) and the worst cut array, the margin;
sort by any column, group by block, layer or status, filter *Near or over* (from 80 %) or by layer. Rows fill in while nets are
solved. A click selects the net in the viewer, flies there and colours it; double click or the target button goes to the worst
place. *Via cuts* and *Segments* start with the highest share of the limit. The line above the table, and the first line of every export (`# …` in the CSV), says what the numbers rest on: layer data, how devices were
placed, where limits come from, the sampling, how many nets were judged. *Export* writes CSV, JSON or the HTML report. While no net is chosen (also right after loading) the whole layout is coloured by share of the limit.

Limits are those of the viewer's *Technology* window (*Edit limits…*), per layer and separately for average, rms and peak.
Changing one recomputes ratios only; changing a conductivity or a resistance there solves the nets on that layer again. An edited thickness (viewers that let you edit it) counts for the density and for the split. As long as estimated limits are in use the panel says how many.

### One net

* **Current**: average, rms or peak. **Colour**: share of the limit (blue to amber up to the limit, then red without a transition;
  layers without a limit in a neutral violet grey, named in the panel) or density on a logarithmic scale.
* The net is drawn in front of the metal that covers it, the rest in neutral grey; *See through other metal* switches that off.
* *Segments* and *Via cuts* in the dock list all of them. Pointing at metal in the 3D view shows layer, width, current, density and
  share; a click keeps the read-out and finds the row.
* Arrows are static. Average: direction of the dc current. Rms and peak: an alternating current has no direction, so they show the
  sense relative to the dominant in-phase component of the net; all of them turn together every half period.
* **One instant**: the slider moves through the window, with buttons for one sample and one period. Only the colours of the net change
  while it moves; directions and labels follow when it rests. Values are compared with the peak limit. The plot is the current of the
  chosen segment or cut array (at first: the most loaded segment).

### With the rest of the viewer

* The simulated currents become the shared excitation document (`source: "simulation"`), so EMprobe drives a coil with its real
  amplitude and phase. The current through a coil is given at the two ports of its winding, the same places a default drive uses
  (`measuredAt`: where the simulation has it). A document you loaded yourself is not replaced unless you say so.
* **After an edit of the layout** (the file is written again) only what you look at is brought up to date. The net on show, its colours,
  metric, instant, tab and searches come back at once in the numbers of the new layout; it is solved again only when the edit
  reaches it (one of its shapes went, a new one touches it, or devices, pins or layer data changed). The table of all nets and the
  coloured overview keep their former values, marked *Outdated*, until you press **Update**; nets that look the same then keep their result.
  A net you open meanwhile is solved in the new layout and its row is replaced. With the mode off nothing is done until it is used. While it is on, the service
  indexes a new version of the file as soon as it appears, so that the answer is mostly ready when the picture is.
* Links: `?mode=iprobe&iprobe.waveforms=<path>&iprobe.net=<net>&iprobe.metric=avg|rms|peak&iprobe.colour=limit|density&iprobe.map=<path>&iprobe.tech=<path>`.

### Try it without a design

*Examples → Iprobe → LC oscillator with currents* opens a fictional oscillator whose simulated currents are part of the plugin; press **Load
these currents**. No design tool is needed. RCprobe shows its parasitics, EMprobe the field of its coil at the simulated amplitude.
`python -m iprobe demo DIR` writes the same as files (`layout.json`, `tech.json`, `waveforms/`), for the command line or to load by path (*Load → Local file path*); with
`--drawn` also a clock buffer. To run the simulation yourself, open the oscillator and give `examples/iprobe/lc_oscillator_tb.scs` as the netlist (needs Spectre).
