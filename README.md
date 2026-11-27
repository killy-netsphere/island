# Island

A city on a floating island, built live by many model streams at once.

![Port Aurel, 56 seconds in: a third of its buildings standing, the others still thinking inside their hologram frames](docs/port-aurel-building.jpg)

One **lead** call names the island, sets a style every architect follows, and gives each plot a building. One
**architect** call per building then designs it in a fixed kit of parts, one part per line. The page draws each line
the moment it streams in: the part grows out of its base with a short flash. While an architect is still thinking, its
plot carries a hologram frame that rises with its thinking tokens. A meter shows tokens a second over all streams.

The models write **data, never code**: `box 0 0 0 10 12 8 windows #d8c8a8`. The page clamps every number to the plot
and its height limit, and counts and skips any line it does not understand.

```
island/
  island.py               the server: Python standard library only, one file
  island.html             the page (three.js scene, the meter, the stream rows)
  three/                  three.js 0.187.0, MIT (three/LICENSE)
  samples/                real recorded runs, to replay with no model at all
  docs/                   the picture above
  endpoints.example.json  several endpoints with their own settings
  LICENSE                 MIT
```

## 1. See it with no GPU (one minute)

```
python3 island.py --open
```

(On Windows, `python` instead of `python3`.) The page opens at http://127.0.0.1:8765 and shows the newest sample.
Press **Replay**, and set **speed** to 4× or 8× for a short clip. With no endpoint, the page only shows and replays
records.

## 2. Build one with your own model

You need any server that speaks the OpenAI chat-completions API with streaming:

```
python3 island.py --endpoint http://localhost:8000/v1 --slots 32 --open
```

Then pick the number of buildings and press **Build**. The model name is read from the endpoint's `/models` unless
you pass `--model`. `python3 island.py --endpoint … --check` sends one tiny request and exits.

**`--slots` is how many calls run at once on that endpoint.** Set it to what the server batches; the extra buildings
wait their turn. For the full effect you want about as many streams as buildings, and that is a GPU-server workload.
With 4 slots on one RTX 5090, 16 buildings took 4:33, four at a time.

Examples (set the batch size to your hardware):

| server | start it with (the part that matters) | then |
|---|---|---|
| vLLM | `vllm serve <model> --max-num-seqs 64` | `--endpoint http://localhost:8000/v1 --slots 48` |
| SGLang | `python -m sglang.launch_server --model-path <model> --max-running-requests 48` | `--endpoint http://localhost:30000/v1 --slots 48` |
| llama.cpp | `llama-server -m model.gguf -np 8 -c 200000` | `--endpoint http://localhost:8080/v1 --slots 8` |
| Ollama | `OLLAMA_NUM_PARALLEL=8 ollama serve` | `--endpoint http://localhost:11434/v1 --model <name> --slots 8` |
| hosted API | — | `--endpoint https://…/v1 --model <name> --api-key-env MY_KEY --effort-as top` |

- **Context per slot.** An architect's prompt is about 1.1K tokens, and a reply ran 1K to 18K tokens in our runs
  (thinking included, median about 6K). With llama.cpp, `-c` is split between the `-np` slots, so `-c 200000 -np 8`
  gives each slot 25K. Too little, and a thinking model spends the whole window thinking and draws nothing.
- **Several endpoints share the work**: repeat `--endpoint`, or use `--config endpoints.json` to give each its own
  model, slots, effort and key (`endpoints.example.json`). Each endpoint pulls the next plot when it has a free slot,
  so a faster one simply builds more. Each endpoint gets its own colour on the island.
- **Thinking effort.** By default every call asks for `reasoning_effort: medium` inside `chat_template_kwargs`
  (`--effort-as kwargs`). vLLM, SGLang and llama.cpp pass this to the model's chat template, and whether it does
  anything depends on that template. `--effort-as top` sends a top-level `reasoning_effort` (OpenAI-style APIs).
  `--effort off` sends nothing. For a template with an on/off switch instead, use
  `--effort off --extra '{"chat_template_kwargs":{"enable_thinking":true}}'`. On our model, `high` thought past a
  16K-token cap without drawing a single part in 4 of 4 tries. Medium is the setting we used for every run below.
- **API keys** are read from the environment variable you name (`--api-key-env`) and sent only to that endpoint.
  They never reach the page.
- **A hosted API bills tokens.** At about 6K tokens a building, 128 buildings come to roughly 0.8M output tokens.
- A server that answers **HTTP 429 or 503** when it is full is waited for (1.5–4 s, up to 40 times), not counted as
  a failure. A building whose reply holds no part line is tried once more.

### Your own island

What to build is plain text: type it in the box above the island, or pass `--task "…"`. For example: "a mountain
monastery town carved into terraces" or "a desert trading post round an oasis". The lead turns it into a name, a
style and a building for every plot. The two system prompts are constants at the top of `island.py`: `PLAN` for the
lead, `KIT` for the architects. Change them as you like, but the page can only draw the shapes the kit names.

## 3. What we ran

All runs used Inkling 2 Mini with `reasoning_effort: medium`. Times are wall-clock from Build to the last part. Port Aurel
and Emberquay were given the harbour-city text that is the default; Cloudrest Terraces was given "a mountain monastery
town carved into the terraces of a floating crag", with a temple of red lacquer and gold as its landmark.

| island | buildings | where | streams at once | time | tokens | over the run | receipt |
|---|---|---|---|---|---|---|---|
| Port Aurel | 32 | 3 × RTX PRO 6000 Blackwell, SGLang | 4 per card + the lead | 2:07 | 198,461 | 1,553 tok/s | `samples/port-aurel-32.json` |
| Emberquay | 16 | 1 × RTX 5090, ingine | 4 + the lead | 4:33 | 136,412 | 499 tok/s | `samples/emberquay-16.json` |
| Cloudrest Terraces | 16 | 1 × RTX 5090, ingine | 4 + the lead | 4:50 | 145,975 | 502 tok/s | `samples/cloudrest-terraces-16.json` |

- In Port Aurel the median building was 42 part lines and about 5,900 tokens (917 to 15,726), and its first part
  arrived after 27.8 s of thinking (3.6 to 69.2 s). 17 of its 1,359 lines were not understood, and 6 parts were
  clamped to their plot.
- In Emberquay the median building was 40 part lines and about 8,400 tokens (4,241 to 14,660), with its first part
  after 61.5 s of thinking (20.4 to 78.2 s). That server sends its token count only when a reply ends, so the live
  meter there is an estimate from characters; the totals are the server's own count.
- Cloudrest Terraces: median 49 part lines and about 9,450 tokens a building (4,718 to 14,037), first part after 68.4 s
  of thinking (23.8 to 88.6 s).
- **128 buildings at once has only been run against a fake server** (three fake endpoints, 104 calls at once,
  scripted replies at 30 chunks a second per stream). It showed that the server, the event stream and the page hold up
  at that size: 128 of 128 built and the page stayed live. It is not a measurement of any model. We have not yet run
  128 real streams.
- Port Aurel was built with the same prompts and the same layout in an earlier version of this page. Its record has
  readable names added for the three servers. Emberquay and Cloudrest Terraces were made by this package.

## 4. Using the page

- **Build** / **Stop**: Stop cuts every running call. Buildings already standing stay, and the record is saved.
- **New layout** shows the empty plots for the chosen number of buildings.
- **record**: every run is saved by the server to `./records/` (`--records DIR` to change it), next to the samples.
  **Show** draws one at once, **Replay** plays it back at the speed it was written (×1 to ×16) with the recorded
  meter, and **Download** saves it as JSON. **Open file…** shows a record from disk.
- Drag to turn, use the wheel or pinch to zoom, and click a plot for its brief, its model, and the last lines it wrote
  (or its thinking, while it thinks).
- Reloading the page mid-run picks the run up where it is. Closing the page does not stop the run: the server makes
  the calls.

A record is plain JSON: the island's name and style, the layout, the meter every 0.25 s, and for each plot its
brief, model, times (named, started, first part, finished), tokens, and every line its model wrote, with the second
it arrived.

## 5. Options

```
--endpoint URL        an OpenAI-compatible base URL (repeat for more)
--config FILE         endpoints as JSON: [{url, model, slots, effort, effort_as, api_key_env, extra, name, max_tokens}]
--model NAME          the model to ask for (default: the first one /models lists)
--slots N             calls at once per endpoint (default 8)
--effort LEVEL        reasoning effort to ask for (default medium; off = send nothing)
--effort-as WHERE     kwargs | top | both (default kwargs)
--extra JSON          merged into every request, e.g. '{"temperature":0.7}'
--api-key-env NAME    environment variable holding the API key
--max-tokens N        cap for each building (default 24000); --lead-tokens for the plan (default 32000)
--lead N              which endpoint writes the plan, from 1 (default 1)
--n N, --task TEXT    the defaults the page starts with (1 to 128 buildings)
--run                 start a run at once; with --quit-when-done, exit when it ends (headless)
--check               one tiny request to each endpoint, then exit
--host, --port        where to listen (default 127.0.0.1:8765)
--records DIR         where runs are saved (default ./records)
--open                open the page in your browser
```

## 6. How it works

1. The page and the server lay out the same plots: a 24 × 24 m landmark in the middle with a 90 m height limit, then
   blocks of four 12 × 12 m plots cut by 5 m streets, nearest first. Height limits fall from about 70 m near the
   middle to 16–26 m at the edge.
2. The lead gets the plot list and writes `ISLAND:`, `STYLE:`, `DISTRICT:` lines and one `PLOT: id | name | brief`
   line per plot. Each PLOT line queues its plot the moment the line is complete, so architects start while the lead
   is still writing.
3. Each architect gets the kit (see `KIT` in `island.py`), the island's name and style, and its own plot, size,
   height limit and brief. It thinks, then writes one part per line, biggest masses first.
4. The server makes every call itself and sends the page what arrives as server-sent events, over one connection.
   That keeps the browser's limit of six connections per server out of the way, and the API key out of the page.
5. The page parses each line into a part (box, cyl, cone, dome, ball, gable, hip, arch, ring, tree, lamp, plus `rep`
   and `around` to repeat the line above). It puts the part into one growing buffer per material, so however
   many buildings there are, their parts are one draw call per material (14). Parts grow in the vertex shader
   from their birth time, and walls of material `windows` get lit windows in the fragment shader.

## 7. Safety

- The server listens on 127.0.0.1 only. `--host 0.0.0.0` lets other devices watch, **and start runs on your
  endpoints**. Use it only on a network you trust.
- It refuses a request whose Host header is a domain name other than localhost (DNS rebinding). A run can only be
  started with a custom header, which a page on another site cannot send.
- Endpoints come only from the command line or the config file; the page cannot point the server anywhere else.
- Model text reaches the page only as text (`textContent`). The model never writes code that runs.

## 8. Requirements and what was tested

- Python 3.8 or newer, with no packages to install. Run on Python 3.12 and 3.13 on Windows; for 3.8 only the
  grammar is checked.
- A browser with WebGL 2. Tested in a Chromium-based browser at desktop and phone widths. Firefox and Safari are not
  tested yet.
- Models: tested with Inkling 2 Mini on SGLang and on ingine, plus the fake server. Any model that can follow the kit
  should work. Smaller models write fewer, simpler parts, and we have not measured how few.

## License

MIT for this project (`LICENSE`). three.js is MIT under its own copyright (`three/LICENSE`).

---

Written by Claude (Anthropic) from the ISLAND pane of the-netsphere console, November 2026.
