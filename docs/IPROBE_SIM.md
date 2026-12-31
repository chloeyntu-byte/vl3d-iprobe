# Iprobe simulation data: from a testbench to terminal currents

Iprobe shows the currents that really flow in a layout. This package produces them: it takes the
testbench you already have for the circuit, saves the current at **every terminal of every device** and at
the pins of the circuit, runs one transient, and writes a compact waveform file
(`vl3d.waveforms.v1`). The circuit can be anything: an amplifier, a divider, a bias block, an oscillator.

```
python -m iprobe.sim run --tb  LIB/CELL[/VIEW] --cds-lib cds.lib --stop 50n -o waves/   # cellview
python -m iprobe.sim run --netlist tb.scs                        --stop 50n -o waves/   # your own netlist
python -m iprobe.sim check waves/ --nets 10
```

The same from Python: `iprobe.sim.run(out, tb=…, cds_lib=…)` or `run(out, netlist_file=…)`; it returns the
summary the command prints. Failures are raised as one of `iprobe.sim.ERRORS` with a sentence that says
what is missing.

## What you need to provide

| Entry | You provide | Tools needed |
|---|---|---|
| `--tb` | a testbench cellview and the `cds.lib` that finds it | batch design environment + Spectre |
| `--netlist` | a Spectre netlist that simulates as it is: sources, models, the circuit as a subcircuit instance | Spectre |
| `convert` | a netlist and an existing transient result | none (Python + NumPy) |

* The testbench contains **one instance of the circuit that has the layout** (the DUT), at any level. Tell the tool the
  top cell of the layout (`--layout-cell CORE`): the instance of that cell is taken, also when an annotation tool
  has renamed it (`CORE__2`). Without it the DUT is found when it is the only instance of a design subcircuit or clearly the
  largest; otherwise name it: `--dut I0`, `--dut X1/X2` for a nested one, `--dut .` for a netlist that *is* the circuit.
* **Views.** `maestro`: the models, variables, options and analyses of the test are used (`--test NAME` to
  choose one, `--corner NAME` for a corner). `config` or `schematic`: the cellview names no model files of its own (the
  netlist has at most the defaults of the process library), so give them with `--model FILE:SECTION`, together with
  `--drop-models` when the defaults do not suit, and design variables with `--var NAME=VALUE`.
  Without a view, `maestro` is preferred, then `config`, then `schematic`.
* **Corners.** Without `--corner` the nominal set-up of the test is used. With it, the corner's variables,
  temperature, model files and model group are applied; a model file the test already includes is replaced by the
  corner's section of it (the header's `notes` say which). A variable with several values has to be fixed with
  `--var`.
  `--drop-models --model FILE:SECTION …` replaces all model files by hand.
* Nothing is guessed. Undefined models, variables without a value and missing include files stop the run
  and are named.

All cellviews are opened read-only and the user's netlist is never changed: files that need an edit are
copied to the work directory.

## Tool set-up

By default `spectre` and `virtuoso` are taken from `PATH`. Everything site-specific is a setting, given on
the command line, in the environment, or in a JSON file named by `IPROBE_CONFIG`
(default `~/.config/iprobe/config.json`):

| Option | Environment | JSON key | Meaning |
|---|---|---|---|
| `--spectre` | `IPROBE_SPECTRE` | `spectre` | simulator command |
| `--virtuoso` | `IPROBE_VIRTUOSO` | `virtuoso` | netlister command |
| `--env-script` | `IPROBE_ENV_SCRIPT` | `envScript` | shell script sourced before a tool (paths, licence) |
| `--wrapper` | `IPROBE_WRAPPER` | `wrapper` | command put in front, e.g. a queue; `{resource}` becomes `spectre` or `virtuoso` |
| `--display` | `IPROBE_DISPLAY` | `display` | X display for the batch netlister |
| | | `env` | extra environment variables for the tools |

## What is simulated

One transient. The settings of the testbench win over the defaults, your options win over both.

* **Stop time**: `--stop`, else the testbench's own, but not more than 50 ns.
* **Accuracy**: a transient in the testbench keeps its `maxstep`, `errpreset`, `method` and so on. Without
  one: `errpreset=conservative method=gear2only`, and `maxstep` = 1/20 of the period when a frequency is known
  (`--f0`, or the fundamental of a harmonic-balance or shooting analysis in the testbench). Transient noise is
  switched off. On a 10 GHz oscillator these defaults gave every terminal RMS current above 1 µA within about
  1 % of a run with 20 times smaller steps. A testbench with `errpreset=moderate` and no `method` integrates
  trapezoidally: large currents were within 3 %, but numerical ringing nearly tripled some microampere-level ones.
  `--errpreset conservative --method gear2only` overrides it.
* **Other analyses and save statements** of the testbench are removed from the copy. Initial conditions stay.
* **Oscillators** need something to start them. Initial conditions or a pulse in the testbench are used as
  they are. If the testbench has only a steady-state oscillator analysis, a short 1 mA pulse is applied
  between its two nodes; `--kick A,B[,AMPS,SECONDS]` does it by hand.
* **Saved**: only currents, plus the voltages of the DUT pins (to find the period), and only from
  `--keep` before the end (default: 40 % of the stop time, at most 60 periods when the frequency is known; up to 80 %
  when that is what the requested number of periods of the slowest periodic source takes).
  The raw result is deleted after the waveform file has been written, read back and checked
  (`--keep-raw` keeps it).

### Which level is a device

The level that exists as one instance in the layout. A cell of the design is entered; these are not:

* primitives and compact-model instances (`resistor`, a BSIM card, …);
* subcircuits that come from a model library: a file included with a section, one that contains
  sections or model cards, or one whose subcircuits consist of simulator elements only (the coil and resistor models of
  several foundries). So an RF transistor, a MIM or MOM capacitor or a poly resistor is **one device with
  its outer terminals**, not the parasitic network inside its model;
* inline subcircuits.

`--device-cell PATTERN` treats a design cell as one device, `--hierarchy-cell PATTERN` enters an inline one, and
`--design-file TEXT` marks an included file as part of the design.

### Which statement saves the currents

One `save instance:currents` per device instead of a global `currents=all`: the global option also saves
everything inside the process models, and gives subcircuit terminals only together with
`subcktprobelvl`, for all levels. Two-terminal primitives return one current; the other side is its negative.
Spectre inserts ideal current probes for subcircuit terminals. That adds unknowns but no elements.

A multiplied device (`m`), also through multiplied parents, returns the total of all copies; `device.multiplier`
is that total count.

## The time window

`--window auto` (default) looks for a common period of the moving pin voltages (or of the largest currents
when no pin moves). It keeps the last 10 whole periods; a divider therefore gets the period of its slowest
output. `--window periods:N` changes the number. The header reports amplitude and frequency period by period
(`window.steady`) and says **NOT settled** when they still move.

Without a common period, or with `--window tail[:TIME]`, the last part of the record is kept; `--window full`
keeps everything that was saved.

The samples are uniform in time: 128 per period (`--points-per-period`), never more than 4000 in total
(`--max-points`). All signals pass through the same linear interpolation, so currents that sum to zero
still do. `peakA` also looks at the simulator's own time points, so it can be slightly above the samples.
Without a period `avgA` and `rmsA` are integrated over the simulator's points.

## The file

A directory with `waveforms.json` and `currents.f32` (little-endian float32, rows × time; or the rows as text in `matrix.values`), or one `.npz`
when the output name ends in `.npz`. `iprobe.sim.read(path)` returns `(header, matrix)`.

* **Sign**: `+` flows from the net into the device terminal; for `ports`, `+` flows from outside into the DUT.
* **Names** are the netlist's, without escapes: `BANK<1>/CP`, terminal `top`, net `outp`. Net names are
  relative to the DUT: a pin name, `GM/n1` for an internal net, or the global's own name (`0`, `vdd!`).
* Beyond the contract the header has:

| Field | Meaning |
|---|---|
| `kirchhoff` | residual per net: RMS of the sum of all currents on the net ÷ RMS of the current through it; `violations` (> 2 %), the ten `worst`, and `skipped` nets with the reason |
| `netGroups` | nets joined by an ideal ammeter (`iprobe`): one conductor in the layout, several names in the schematic |
| `dut.tiedPins` | DUT pins that the testbench connects together |
| `missing` | instances or terminals without a current, with the reason |
| `window.steady` | per-period peak-to-peak and frequency of the reference signal |
| `terminals[].implicit` | current that leaves a process model through a global net; derived from the other terminals |
| `source.settings`, `notes` | step size, preset, method; everything decided on the way |

## Data volume

Raw result = 8 bytes × (device terminals + pins) × saved time points. Waveform file = 4 bytes × rows × samples:
150 terminals and 1280 samples give 0.8 MB, 10 000 terminals 51 MB (use fewer periods or points for such).

## When it fails

| Message | Look at |
|---|---|
| the netlister did not produce a netlist | `<workdir>/netlister/netlister.log`, `console.log` |
| the simulation failed | the message carries the first errors; full log `<workdir>/run/simulator.log`, deck `deck.scs` |
| several instances can be the DUT | choose with `--dut`; `python -m iprobe.sim inspect --netlist …` lists them |
| `window.note` says NOT settled | longer `--stop`; an oscillator that did not start needs `--kick` |
| a net under `kirchhoff.violations` | a device with a hidden connection, or a loose `reltol` in the testbench |
| `missing` entries | instances switched off by a condition or `m=0`, or models that return no current |

Use `--workdir DIR` to keep all of this; without it a temporary directory is used and removed on success.
`--dry-run` writes the deck and stops.

## Limits

* Netlists in Spectre language as netlisters write them, and the usual SPICE element cards. Other SPICE dialects
  are not covered.
* Behavioural and Verilog-A devices are saved like any other, as far as the simulator returns currents.
* Frequency-domain results are not read; the tool needs the transient.
