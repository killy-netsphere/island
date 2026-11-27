#!/usr/bin/env python3
"""ISLAND: a city on a floating island, built live by many model streams at once.

One lead call names the island, sets one style and gives every plot a building. Then one architect call per
building designs it in a fixed kit of parts, one part per line, and the browser draws every line the moment it
arrives. Any OpenAI-compatible chat endpoint works (vLLM, SGLang, llama.cpp, Ollama, a hosted API); several
endpoints share the work.

    python3 island.py --endpoint http://localhost:8000/v1 --slots 32
    open http://127.0.0.1:8765

This file is the whole server: Python 3.8+, standard library only. It serves island.html, makes every model call
itself (so the browser holds one connection however many streams run, and no API key ever reaches the page), and
streams what the models write to the page as server-sent events. Every run is saved to ./records as JSON.
"""
import argparse, http.client, json, math, os, queue, random, re, socket, sys, threading, time, traceback, urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.0.0"
HERE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------- the prompts
KIT = """You are one architect on a team building a city on a floating island. Each of you designs ONE building at the same time, on your own plot, from the lead's plan. Your building is drawn from your reply AS YOU WRITE IT, one part per line, so every line must be exact.

THE PLOT: x runs across the plot's width, z across its depth, y is up; 0 0 0 is the middle of the plot at ground level. The street is on the +z side, so the front of the building faces +z. Units are metres. Stay inside the plot and under the height limit you are given.

ONE PART PER LINE. x y z is always the BOTTOM CENTRE of the part.
box   x y z w h d    a block: w across x, h up, d across z
cyl   x y z r h      a round tower, column or tank. top=R tapers it to radius R at its top; sides=N (3 to 12) makes it faceted
cone  x y z r h      a spire or a pointed roof (sides=N allowed)
dome  x y z r        half a sphere standing on y
ball  x y z r        a sphere resting on y
gable x y z w h d    a pitched roof: h is its rise, the ridge runs along x (ridge=z turns it to run along z)
hip   x y z w h d    a four-sided roof rising to a point
arch  x y z w h d    a block with a round-topped opening through it along z: a gate, a bridge, an arcade
ring  x y z r        a flat ring at height y (tube=T sets its thickness): a rim, a balcony rail, a halo
tree  x z h          a tree of height h standing on the ground
lamp  x y z          a small glowing light
rep   n dx dy dz     repeat the PREVIOUS part n more times, each copy moved a further dx dy dz
around n             repeat the PREVIOUS part n more times, evenly spaced around the plot's centre (a full circle)

After its numbers a part may name ONE material and ONE colour, in any order:
materials: stone brick plaster concrete wood metal copper gold glass windows tile glow water leaf
colour: #rrggbb
"windows" is a wall with lit windows drawn on it: use it for the walls of floors people live or work in, and never draw single windows yourself. "glow" shines. A part with no material is plaster. turn=D (degrees) turns a box, gable, hip or arch about its own vertical axis.

Example lines:
box 0 0 0 10 12 8 windows #d8c8a8
gable 0 12 0 10.6 3 8.6 tile #8a3b2a
cyl 4 0 -3 1.5 18 stone
cone 4 18 -3 1.8 5 copper
box -3 0 4.5 1 3 1 stone
rep 3 2 0 0
tree -4 0 6
lamp 0 3 4.2

Rules:
- Think the design through first: the masses, then the roofs, then the details. Then reply with the part lines and NOTHING else: no code fence, no comments, no numbering, no prose.
- Biggest masses first, so the building stands early; details last.
- Write between 60 and 220 parts: the detail is what makes a building worth looking at from above (cornices, buttresses, chimneys, balconies, steps, railings, lamps, trees). Use rep and around for anything repeated: columns, floors, fences, battlements.
- Parts must touch or stack: a part floating in the air looks broken. A roof starts at the height where its walls end.
- Keep to the island's STYLE so the city reads as one place."""

PLAN = """You are the lead architect. A team of architects will each design ONE building on a floating island AT THE SAME TIME, each seeing only the island's name and style and your line for its own plot, never each other's work. Make the island one coherent place: a name, a shared style, districts, and a building for every plot that fits where the plot lies.

You are given the plots: an id, where it lies (centre, town or edge), its size in metres and its height limit. Give EVERY plot exactly one PLOT line, in the order given. The centre plot is the island's landmark.

Reply in exactly this form and nothing else:
ISLAND: a name
STYLE: one or two sentences every architect follows: the era and mood, the main materials, 3 to 5 colours as #rrggbb
DISTRICT: a name | P001-P012 | its character in a few words
PLOT: P001 | the building's name | what it is and how it looks: its shape, height, roof and one detail worth seeing (at most 30 words)
PLOT: P002 | ..."""

DEMO_TASK = ("A harbour city at dusk on a floating island: stone quays, boathouses and lighthouses along the edge, markets, "
             "guild halls and tall merchant houses in the town, and a great cathedral-lighthouse as the landmark in the middle.")
SIZES = [9, 16, 24, 32, 48, 64, 96, 128]
MAX_LINES = 500          # a writer is cut after this many lines
STALL_S = 240            # a call that sends nothing for this long is dropped
BUSY_TRIES = 40          # HTTP 429/503 ("busy") is waited out this many times, 1.5-4 s apart

# ---------------------------------------------------------------- the plots (the page has the same layout)
PLOT, STREET = 12, 5
PITCH = 2 * PLOT + STREET


def hhash(s):
    x = 2166136261
    for ch in s:
        x = ((x ^ ord(ch)) * 16777619) & 0xFFFFFFFF
    x = ((x ^ (x >> 15)) * 2246822519) & 0xFFFFFFFF
    return (x >> 8) % 360


def jround(v):
    return int(math.floor(v + 0.5))


def layout(n):
    """P001 = the landmark (two plots by two) in the middle; then blocks of four plots, nearest first. A plot's own
    frame has its street on +z, so a plot on the north half of its block is turned half round."""
    K = int(math.ceil(math.sqrt(n / 4))) + 2
    c = []
    for bi in range(-K, K + 1):
        for bj in range(-K, K + 1):
            if not bi and not bj:
                continue
            for ox, oz in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
                cx, cz = bi * PITCH + ox * PLOT / 2, bj * PITCH + oz * PLOT / 2
                c.append({"cx": cx, "cz": cz, "rot": 0 if oz > 0 else math.pi, "bi": bi, "bj": bj,
                          "d": math.hypot(cx, cz) + (hhash("%d,%d" % (bi, bj)) % 9) * .35})
    c.sort(key=lambda p: p["d"])
    pick = c[:max(0, n - 1)]
    dmax = max([20] + [p["d"] for p in pick])
    out = [{"id": "P001", "zone": "centre", "w": 2 * PLOT, "d": 2 * PLOT, "cap": 90, "cx": 0, "cz": 0, "rot": 0, "bi": 0, "bj": 0}]
    for i, p in enumerate(pick):
        f = p["d"] / dmax
        zone = "town" if f < .55 else "edge"
        cap = jround(max(16, 14 + 56 * math.pow(1 - f, 1.3)))
        out.append({"id": "P%03d" % (i + 2), "zone": zone, "w": PLOT, "d": PLOT, "cap": min(cap, 26) if zone == "edge" else cap,
                    "cx": p["cx"], "cz": p["cz"], "rot": p["rot"], "bi": p["bi"], "bj": p["bj"]})
    return out


def num(v):
    return ("%d" % v) if float(v).is_integer() else ("%g" % v)


def plot_line(p):
    return "%s | %s | %s x %s m | height limit %s m" % (p["id"], p["zone"], num(p["w"]), num(p["d"]), num(p["cap"]))


def writer_text(name, style, p):
    return ("THE ISLAND: %s\nSTYLE: %s\n\nYOUR PLOT: %s, %s. It is %s m wide (x from %s to %s) and %s m deep (z from %s to %s); "
            "the street is on the +z side; the height limit is %s m.\nWHAT TO BUILD: %s\n\nDesign it now, then write the parts."
            % (name or "the island", style or "(none given: keep it simple and consistent)", p["id"], p.get("name") or "a building",
               num(p["w"]), num(-p["w"] / 2), num(p["w"] / 2), num(p["d"]), num(-p["d"] / 2), num(p["d"] / 2), num(p["cap"]),
               p.get("brief") or "a building that fits where its plot lies"))


# a line the page can draw? (the page has the full parser; this one only says yes or no, to know a reply held parts)
OPS = {"box": 6, "block": 6, "cube": 6, "wall": 6, "cyl": 5, "cylinder": 5, "tower": 5, "column": 5, "pillar": 5, "cone": 5, "spire": 5,
       "dome": 4, "ball": 4, "sphere": 4, "orb": 4, "gable": 6, "roof": 6, "hip": 6, "pyramid": 6, "arch": 6, "ring": 4, "torus": 4,
       "tree": 3, "lamp": 3, "light": 3, "lantern": 3, "rep": 1, "repeat": 1, "around": 1}
NUMRE = re.compile(r"^[-+]?(\d+\.?\d*|\.\d+)(e[-+]?\d+)?$", re.I)
KEYRE = re.compile(r"^(turn|top|sides|ridge|tube|rot|yaw)[=:]", re.I)


def is_part(s):
    s = re.sub(r"^\s*(?:[-*•>]+|\d+[.)])\s+", "", s).strip()
    if not s or re.match(r"^(```|//|#\s|</?think)", s):
        return False
    t = [w for w in re.split(r"[\s,]+", re.sub(r"[\"'`;()\[\]{}]+", " ", s)) if w]
    if not t:
        return False
    need = OPS.get(t[0].lower().rstrip(":"))
    if need is None:
        return False
    nums, key = 0, False
    for w in t[1:]:
        if NUMRE.match(w):
            if key:
                key = False
            else:
                nums += 1
            continue
        key = w.lower() in ("turn", "top", "sides", "ridge", "tube", "rot", "yaw")
    return nums >= need


def visible(t):
    """What a reply says outside its thinking, for servers that leave <think>...</think> in the content."""
    cut = t.rfind("</think>")
    if cut >= 0:
        return t[cut + 8:].lstrip()
    return "" if re.match(r"^\s*<think>", t) else t


def looped(t):
    """Length to cut when a reply ends in the same text over and over (at least 4 times and 600 characters)."""
    n = len(t)
    p = 12
    while p <= 1500 and 4 * p <= n:
        a = t[n - p:]
        k = 1
        while (k + 1) * p <= n and t[n - (k + 1) * p:n - k * p] == a:
            k += 1
        if k >= 4 and k * p >= 600:
            return (k - 1) * p
        p += 1
    return 0


# ---------------------------------------------------------------- endpoints
class HttpError(Exception):
    def __init__(self, code, text):
        super().__init__("HTTP %d %s" % (code, text[:200]))
        self.code = code


class Stopped(Exception):
    pass


class StreamError(RuntimeError):
    pass


class Endpoint:
    def __init__(self, i, d, args):
        url = str(d.get("url") or "").strip().rstrip("/")
        url = re.sub(r"/chat/completions$", "", url)
        if not re.match(r"^https?://", url):
            raise SystemExit("endpoint %d: the url must start with http:// or https:// (%r)" % (i + 1, url))
        self.url, self.i = url, i
        self.model = d.get("model") or args.model
        self.slots = max(1, int(d.get("slots") or args.slots))
        self.effort = str(d.get("effort") or args.effort)
        self.effort_as = str(d.get("effort_as") or args.effort_as)
        self.extra = d.get("extra") if d.get("extra") is not None else args.extra
        key_env = d.get("api_key_env") or args.api_key_env
        self.key = os.environ.get(key_env, "") if key_env else ""
        if key_env and not self.key:
            raise SystemExit("endpoint %d: the environment variable %s is empty" % (i + 1, key_env))
        self.name = d.get("name") or ""
        self.max_tokens = int(d.get("max_tokens") or args.max_tokens)
        self.continuous = True     # ask for a token count on every chunk; dropped if the server refuses it
        self.cpt = 3.6             # characters per token, learnt from each reply, for the live estimate
        self.lock = threading.Lock()

    def host(self):
        u = urllib.parse.urlparse(self.url)
        return u.netloc

    def headers(self):
        h = {"Content-Type": "application/json", "Accept": "text/event-stream", "User-Agent": "island/" + VERSION}
        if self.key:
            h["Authorization"] = "Bearer " + self.key
        return h

    def detect(self):
        if self.model:
            return
        req = urllib.request.Request(self.url + "/models", headers=self.headers())
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                j = json.loads(r.read().decode("utf-8", "replace"))
            self.model = j["data"][0]["id"]
        except Exception as e:
            raise SystemExit("endpoint %d (%s): could not read /models to find the model name (%s); pass --model" % (self.i + 1, self.url, e))

    def body(self, messages, max_tokens):
        b = {"model": self.model, "messages": messages, "stream": True, "max_tokens": max_tokens,
             "stream_options": {"include_usage": True, "continuous_usage_stats": True} if self.continuous else {"include_usage": True}}
        if self.effort not in ("", "off", "default"):
            if self.effort_as in ("kwargs", "both"):
                b["chat_template_kwargs"] = {"reasoning_effort": self.effort}
            if self.effort_as in ("top", "both"):
                b["reasoning_effort"] = self.effort
        for k, v in (self.extra or {}).items():
            if isinstance(v, dict) and isinstance(b.get(k), dict):
                b[k] = dict(b[k], **v)
            else:
                b[k] = v
        return b

    def stream(self, messages, max_tokens, on_delta, run, stall):
        """One streamed chat call. on_delta(content, reasoning, engine_tokens_or_None) after every chunk.
        Returns (content, reasoning, completion_tokens, finish_reason, engine_count)."""
        for attempt in (0, 1):
            data = json.dumps(self.body(messages, max_tokens)).encode()
            req = urllib.request.Request(self.url + "/chat/completions", data=data, headers=self.headers(), method="POST")
            try:
                resp = urllib.request.urlopen(req, timeout=stall)
            except urllib.error.HTTPError as e:
                txt = e.read().decode("utf-8", "replace") if e.fp else ""
                if e.code in (400, 422) and self.continuous and attempt == 0:
                    self.continuous = False      # perhaps this server does not take continuous_usage_stats: ask again without it
                    continue
                raise HttpError(e.code, txt)
            except (socket.timeout, TimeoutError):
                raise StreamError("no answer for %d s" % stall)
            except urllib.error.URLError as e:
                raise StreamError("could not connect: %s" % e.reason)
            break
        c, r, tok, fin, live = "", "", None, None, None
        run.opened(resp)
        chk = 1500
        try:
            for raw in resp:
                if run.stop.is_set():
                    raise Stopped()
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                p = line[5:].strip()
                if p == "[DONE]":
                    break
                try:
                    j = json.loads(p)
                except ValueError:
                    continue
                if j.get("error"):
                    er = j["error"]
                    raise StreamError(str(er.get("message") if isinstance(er, dict) else er)[:200])
                ch = (j.get("choices") or [None])[0] or {}
                d = ch.get("delta") or {}
                if isinstance(d.get("content"), str):
                    c += d["content"]
                rr = d.get("reasoning_content") or d.get("reasoning")
                if isinstance(rr, str):
                    r += rr
                if ch.get("finish_reason"):
                    fin = ch["finish_reason"]
                u = j.get("usage")
                if isinstance(u, dict) and isinstance(u.get("completion_tokens"), int):
                    tok = u["completion_tokens"]
                    if ch:
                        live = tok
                on_delta(c, r, live)
                if len(c) >= chk:
                    chk = len(c) + 1500
                    cut = looped(c)
                    if cut:
                        c, fin = c[:len(c) - cut], "loop"
                        break
                    if c.count("\n") > MAX_LINES:
                        fin = "lines"
                        break
            if run.stop.is_set():
                raise Stopped()
        except (Stopped, StreamError):
            raise
        except (socket.timeout, TimeoutError):
            if run.stop.is_set():
                raise Stopped()
            raise StreamError("no output for %d s" % stall)
        except Exception as e:
            if run.stop.is_set():
                raise Stopped()
            if not isinstance(e, (OSError, http.client.HTTPException, ValueError)):
                traceback.print_exc()
            raise StreamError("the stream broke: %s" % e)
        finally:
            run.closed(resp)
            try:
                resp.close()
            except Exception:
                pass
        eng = tok is not None
        if eng and tok > 50:
            with self.lock:
                self.cpt = self.cpt * .7 + (len(c) + len(r)) / tok * .3
        if tok is None:
            tok = int(round((len(c) + len(r)) / self.cpt))
        return c, r, tok, fin, eng


# ---------------------------------------------------------------- a run
COND = threading.Condition()
STATE = {"run": None, "last": None}


class Run:
    def __init__(self, cfg, task, n):
        self.id = "%x" % int(time.time() * 1000)
        self.cfg, self.task, self.n = cfg, task, n
        self.t0 = time.time()
        self.events = []
        self.stop = threading.Event()
        self.plots = layout(n)
        for p in self.plots:
            p.update({"name": "", "brief": "", "state": "empty", "by": None, "model": "", "tn": None, "ts": None, "tf": None,
                      "te": None, "tok": 0, "thk": 0, "err": "", "lines": [], "busy": 0})
        self.byid = {p["id"]: p for p in self.plots}
        self.name = self.style = ""
        self.live = {}          # stream key -> {"tok", "eng", "shown"}
        self.tok_done = 0       # finished calls, by the engines' count where they send one
        self.shown_done = 0     # finished calls, by the count the meter last showed (so a stream's end is no spike)
        self.peak = 0
        self.rate = []
        self.eng_any = False
        self.lead = None
        self.msg = ""
        self.sum = ""
        self.done = False
        self.spent = 0.0
        self.file = ""
        self._open = set()
        self._olock = threading.Lock()

    def now(self):
        return round(time.time() - self.t0, 2)

    def emit(self, ev):
        ev.setdefault("t", self.now())
        with COND:
            self.events.append(ev)
            COND.notify_all()

    def opened(self, resp):
        with self._olock:
            self._open.add(resp)

    def closed(self, resp):
        with self._olock:
            self._open.discard(resp)

    def cut_all(self):
        """Stop: close every open stream now (the servers then drop the requests)."""
        self.stop.set()
        with self._olock:
            rs = list(self._open)
        for r in rs:
            try:
                sock = r.fp.raw._sock
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass

    def track(self, key, tok, eng):
        with COND:
            s = self.live.setdefault(key, {"tok": 0, "eng": False, "shown": 0})
            s["tok"], s["eng"] = tok, eng
            s["shown"] = max(s["shown"], tok)

    def untrack(self, key, final):
        with COND:
            s = self.live.pop(key, None)
            self.shown_done += s["shown"] if s else final
            self.tok_done += final

    def total(self):
        """What the meter counts: the live count of every stream, kept as it last was when the stream ends. Where a
        server sends its count only at the end, the live count is an estimate from characters, and swapping it for the
        final count at the end would show as a spike."""
        return self.shown_done + sum(s["shown"] for s in self.live.values())

    # ---- the meter: tokens over all streams in the last 1.5 s, every 0.25 s
    def meter(self):
        hist = []
        while not self.done:
            time.sleep(.25)
            with COND:
                tot, n, eng = self.total(), len(self.live), sum(1 for s in self.live.values() if s["eng"])
            now = time.time()
            hist.append((now, tot))
            while hist and now - hist[0][0] > 1.5:
                hist.pop(0)
            v = 0
            if len(hist) > 1 and hist[-1][0] > hist[0][0]:
                v = max(0, (hist[-1][1] - hist[0][1]) / (hist[-1][0] - hist[0][0]))
            if self.done:
                break
            if eng:
                self.eng_any = True
            self.peak = max(self.peak, v)
            self.rate.append([self.now(), int(round(v))])
            self.emit({"k": "rate", "v": int(round(v)), "live": n, "eng": eng})

    # ---- the lead's reply, read as it streams; each PLOT line queues its plot for a writer at once
    def read_plan(self, text, final, q, seen):
        lines = visible(text).split("\n")
        upto = len(lines) if final else len(lines) - 1
        for i in range(seen[0], upto):
            s = re.sub(r"^\s*[-*•]\s*", "", lines[i]).strip()
            m = re.match(r"^ISLAND\s*:\s*(.+)$", s, re.I)
            if m:
                self.name = m.group(1).strip()[:60]
                self.emit({"k": "meta", "name": self.name, "style": self.style})
                continue
            m = re.match(r"^STYLE\s*:\s*(.+)$", s, re.I)
            if m:
                self.style = m.group(1).strip()[:600]
                self.emit({"k": "meta", "name": self.name, "style": self.style})
                continue
            m = re.match(r"^PLOT\s*:\s*(.+)$", s, re.I)
            if m:
                f = [x.strip() for x in m.group(1).split("|")]
                p = self.byid.get((f[0] if f else "").upper())
                if p is not None and p["state"] != "empty":
                    p = None
                if p is None and not re.match(r"^P\d+$", f[0] if f else "", re.I):
                    p = next((x for x in self.plots if x["state"] == "empty"), None)
                    f.insert(0, p["id"] if p else "")
                if p is None:
                    continue
                p["name"] = (f[1] if len(f) > 1 and f[1] else "a building")[:70]
                p["brief"] = " | ".join(f[2:])[:400]
                p["state"], p["tn"] = "named", self.now()
                self.emit({"k": "named", "p": p["id"], "name": p["name"], "brief": p["brief"]})
                q.put(p)
        seen[0] = max(seen[0], upto)

    def call(self, ep, key, messages, max_tokens, on_text):
        """A streamed call with the live token count kept for the meter and a 'tk' event every 0.4 s."""
        st = {"last": 0.0, "first": None}

        def od(c, r, live):
            est = live if live is not None else int(round((len(c) + len(r)) / ep.cpt))
            self.track(key, est, live is not None)
            vis = visible(c)
            if st["first"] is None and vis.strip():
                st["first"] = est
            on_text(c, r, est)
            now = time.time()
            if now - st["last"] >= .4:
                st["last"] = now
                th = re.sub(r"\s+", " ", (r or (c if not vis else ""))[-160:]).strip() if not vis.strip() else ""
                self.emit({"k": "tk", "p": key, "n": est, "th": th})

        try:
            c, r, tok, fin, eng = ep.stream(messages, max_tokens, od, self, self.cfg.stall)
        except BaseException:
            self.untrack(key, self.live.get(key, {}).get("shown", 0))
            raise
        self.untrack(key, tok)
        if eng:
            self.eng_any = True
        thk = st["first"] if st["first"] is not None else tok
        return c, r, tok, fin, min(thk, tok)

    def build(self, ep, p):
        """One architect call for one plot. HTTP 429/503 is waited out; a reply with no part line fails the plot."""
        for busy in range(BUSY_TRIES + 1):
            p.update({"state": "think", "by": ep.name, "model": ep.model, "ts": self.now(), "tf": None, "te": None, "lines": [], "err": ""})
            self.emit({"k": "start", "p": p["id"], "by": ep.name, "model": ep.model})
            seen = [0]
            nparts = [0]

            def on_text(c, r, est, final=False):
                v = visible(c).split("\n")
                upto = len(v) if final else len(v) - 1
                for i in range(seen[0], upto):
                    s = v[i]
                    if not s.strip():
                        continue
                    t = self.now()
                    s = s[:200]
                    p["lines"].append([t, s])
                    if is_part(s):
                        nparts[0] += 1
                        if p["tf"] is None:
                            p["tf"] = t
                    self.emit({"k": "ln", "p": p["id"], "s": s, "t": t})
                seen[0] = max(seen[0], upto)

            try:
                msgs = [{"role": "system", "content": KIT}, {"role": "user", "content": writer_text(self.name, self.style, p)}]
                c, r, tok, fin, thk = self.call(ep, p["id"], msgs, ep.max_tokens, on_text)
                on_text(c, r, tok, True)
                p.update({"tok": tok, "thk": thk, "te": self.now()})
                if not nparts[0]:
                    raise RuntimeError("cut by the token limit before any part" if fin == "length" else "the reply held no part line")
                p["state"], p["cut"] = "done", fin == "length"
                self.emit({"k": "done", "p": p["id"], "state": "done", "tok": tok, "thk": thk, "fin": fin or ""})
                return
            except Stopped:
                p["state"] = "done" if nparts[0] else "named"
                p["te"] = self.now()
                self.emit({"k": "done", "p": p["id"], "state": p["state"], "tok": p["tok"], "thk": p["thk"], "fin": "stopped"})
                return
            except Exception as e:
                m = str(e)
                p["te"] = self.now()
                if isinstance(e, HttpError) and e.code in (429, 503) and not nparts[0] and busy < BUSY_TRIES and not self.stop.is_set():
                    p["state"], p["busy"] = "named", p["busy"] + 1
                    self.emit({"k": "wait", "p": p["id"]})
                    self.stop.wait(1.5 + random.random() * 2.5)
                    if self.stop.is_set():
                        return
                    continue
                if self.stop.is_set():
                    p["state"] = "done" if nparts[0] else "named"
                    self.emit({"k": "done", "p": p["id"], "state": p["state"], "tok": p["tok"], "thk": p["thk"], "fin": "stopped"})
                    return
                p["state"], p["err"] = ("done" if nparts[0] else "fail"), m[:140]
                self.emit({"k": "done", "p": p["id"], "state": p["state"], "tok": p["tok"], "thk": p["thk"], "err": p["err"], "fin": "error"})
                return

    def main(self):
        cfg, eps = self.cfg, self.cfg.endpoints
        lead = eps[cfg.lead]
        self.lead = {"by": lead.name, "model": lead.model, "te": None, "tok": 0}
        self.emit({"k": "run", "id": self.id, "task": self.task, "n": self.n, "layout": [{k: p[k] for k in ("id", "zone", "w", "d", "cap", "cx", "cz", "rot", "bi", "bj")} for p in self.plots],
                   "endpoints": [{"name": e.name, "model": e.model, "slots": e.slots} for e in eps], "lead": {"by": lead.name, "model": lead.model}})
        threading.Thread(target=self.meter, daemon=True).start()
        q = queue.Queue()

        def worker(ep):
            while True:
                p = q.get()
                if p is None:
                    q.put(None)
                    return
                if self.stop.is_set():
                    continue
                self.build(ep, p)
                if p["state"] == "fail" and not p.get("again") and not self.stop.is_set():
                    p["again"] = True
                    self.build(ep, p)

        # each endpoint takes as many plots at once as it has slots; a faster endpoint simply takes more of them
        work = [threading.Thread(target=worker, args=(e,), daemon=True) for e in eps for _ in range(min(e.slots, self.n))]
        for w in work:
            w.start()
        try:
            seen = [0]
            msgs = [{"role": "system", "content": PLAN}, {"role": "user", "content": "THE ISLAND: " + self.task + "\n\nTHE PLOTS (%d):\n" % self.n + "\n".join(plot_line(p) for p in self.plots)}]
            for busy in range(BUSY_TRIES + 1):
                try:
                    c, r, tok, fin, thk = self.call(lead, "lead", msgs, cfg.lead_tokens, lambda c, r, est: self.read_plan(c, False, q, seen))
                    break
                except HttpError as e:
                    if e.code not in (429, 503) or busy >= BUSY_TRIES or seen[0] or self.stop.is_set():
                        raise
                    self.stop.wait(1.5 + random.random() * 2.5)
            self.read_plan(c, True, q, seen)
            self.lead.update({"te": self.now(), "tok": tok})
            self.emit({"k": "ldone", "tok": tok})
            miss = [p for p in self.plots if p["state"] == "empty"]
            for p in miss:
                p.update({"name": "a building", "brief": "a building in the island's style that fits where its plot lies", "state": "named", "tn": self.now()})
                self.emit({"k": "named", "p": p["id"], "name": p["name"], "brief": p["brief"]})
                q.put(p)
            if miss:
                self.msg = "the lead gave no line for %d of %d plots: they were given a plain brief" % (len(miss), self.n)
                self.emit({"k": "msg", "s": self.msg})
        except Exception as e:
            self.msg = "stopped" if self.stop.is_set() else ("the lead failed: " + str(e))[:200]
            self.emit({"k": "msg", "s": self.msg})
            self.cut_all()
        q.put(None)
        for w in work:
            w.join()
        self.finish()

    def finish(self):
        self.spent = self.now()
        ps = self.plots
        ok = sum(1 for p in ps if p["state"] == "done")
        lines = sum(1 for p in ps for _, s in p["lines"] if is_part(s))
        tok = self.tok_done
        self.sum = ("%s: %d of %d buildings, %s part lines, %s tokens (%s) in %d:%02d = %d tok/s over the whole run, peak %d tok/s."
                    % (self.name or "the island", ok, len(ps), format(lines, ","), format(tok, ","), "the engines' count" if self.eng_any else "estimated",
                       int(self.spent // 60), int(self.spent % 60), round(tok / max(1, self.spent)), round(self.peak)))
        self.done = True
        rec = self.record()
        try:
            os.makedirs(self.cfg.records, exist_ok=True)
            slug = re.sub(r"[^a-z0-9]+", "-", (self.name or "island").lower()).strip("-")[:40] or "island"
            fn = "%s-%s-%d.json" % (time.strftime("%Y%m%d-%H%M%S", time.localtime(self.t0)), slug, self.n)
            with open(os.path.join(self.cfg.records, fn), "w", encoding="utf-8") as f:
                json.dump(rec, f, ensure_ascii=False, separators=(",", ":"))
            self.file = fn
        except OSError as e:
            self.msg = "the record could not be saved: %s" % e
        self.emit({"k": "end", "state": "stop" if self.stop.is_set() else "done", "sum": self.sum, "file": self.file, "spent": self.spent,
                   "tok": tok, "peak": round(self.peak), "msg": self.msg})
        print("\n" + self.sum + ("\nrecord: " + os.path.join(self.cfg.records, self.file) if self.file else ""), flush=True)

    def record(self):
        return {"v": 1, "app": "island " + VERSION, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(self.t0)), "task": self.task,
                "name": self.name, "style": self.style, "n": self.n, "spent": self.spent, "tok": self.tok_done, "peak": round(self.peak),
                "eng": self.eng_any, "sum": self.sum, "msg": self.msg, "lead": self.lead,
                "endpoints": [{"name": e.name, "model": e.model, "slots": e.slots, "effort": e.effort, "effort_as": e.effort_as} for e in self.cfg.endpoints],
                "layout": [{k: p[k] for k in ("id", "zone", "w", "d", "cap", "cx", "cz", "rot", "bi", "bj")} for p in self.plots],
                "rate": self.rate[:40000],
                "plots": [{k: p.get(k) for k in ("id", "name", "brief", "state", "by", "model", "tn", "ts", "tf", "te", "tok", "thk", "err", "lines")} for p in self.plots]}


def start_run(cfg, task, n):
    with COND:
        r = STATE["run"]
        if r is not None and not r.done:
            return None
        run = Run(cfg, task, n)
        STATE["run"] = run
        COND.notify_all()
    threading.Thread(target=run.main, daemon=True).start()
    return run


# ---------------------------------------------------------------- the web side
STATIC = {"/": ("island.html", "text/html; charset=utf-8"), "/island.html": ("island.html", "text/html; charset=utf-8"),
          "/three/three.module.js": ("three/three.module.js", "text/javascript"), "/three/three.core.js": ("three/three.core.js", "text/javascript"),
          "/three/OrbitControls.js": ("three/OrbitControls.js", "text/javascript")}


def list_records(cfg):
    out = []
    for folder, sample in ((cfg.records, False), (os.path.join(HERE, "samples"), True)):
        try:
            names = sorted(os.listdir(folder), reverse=True)
        except OSError:
            continue
        for fn in names:
            if not fn.endswith(".json"):
                continue
            path = os.path.join(folder, fn)
            try:
                with open(path, encoding="utf-8") as f:
                    head = json.load(f)
                out.append({"file": fn, "sample": sample, "name": head.get("name") or "", "n": head.get("n") or 0, "at": head.get("at") or "", "sum": head.get("sum") or ""})
            except (OSError, ValueError):
                continue
    return out


def find_record(cfg, fn):
    if not re.match(r"^[\w.-]+\.json$", fn or ""):
        return None
    for folder in (cfg.records, os.path.join(HERE, "samples")):
        path = os.path.join(folder, fn)
        if os.path.isfile(path):
            return path
    return None


class Handler(BaseHTTPRequestHandler):
    cfg = None
    server_version = "island/" + VERSION

    def log_message(self, fmt, *a):
        pass

    def host_ok(self):
        """Refuse a Host header that is a name other than localhost (DNS rebinding); an IP literal is fine."""
        h = (self.headers.get("Host") or "").strip()
        name = h[1:h.index("]")] if h.startswith("[") and "]" in h else h.rsplit(":", 1)[0] if h.count(":") == 1 else h
        name = name.lower()
        if name in ("localhost", "127.0.0.1", "::1") or name in self.cfg.allow_host:
            return True
        return bool(re.match(r"^[0-9.]+$", name) or re.match(r"^[0-9a-f:]+$", name))

    def reply(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.host_ok():
            return self.reply(403, {"error": "host not allowed"})
        u = urllib.parse.urlparse(self.path)
        if u.path in STATIC:
            fn, ct = STATIC[u.path]
            try:
                with open(os.path.join(HERE, fn), "rb") as f:
                    data = f.read()
            except OSError:
                return self.reply(404, {"error": "missing " + fn})
            self.send_response(200)
            self.send_header("Content-Type", ct)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            if u.path in ("/", "/island.html"):
                self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'")
            self.end_headers()
            self.wfile.write(data)
            return
        if u.path == "/favicon.ico":
            return self.reply(204, b"", "image/x-icon")
        if u.path == "/api/config":
            c = self.cfg
            r = STATE["run"]
            return self.reply(200, {"version": VERSION, "endpoints": [{"name": e.name, "model": e.model, "slots": e.slots, "host": e.host(), "effort": e.effort} for e in c.endpoints],
                                    "lead": c.endpoints[c.lead].name if c.endpoints else None, "sizes": SIZES, "task": c.task, "n": c.n,
                                    "running": bool(r and not r.done)})
        if u.path == "/api/records":
            return self.reply(200, list_records(self.cfg))
        if u.path == "/api/record":
            path = find_record(self.cfg, (urllib.parse.parse_qs(u.query).get("file") or [""])[0])
            if not path:
                return self.reply(404, {"error": "no such record"})
            with open(path, "rb") as f:
                return self.reply(200, f.read())
        if u.path == "/api/events":
            return self.events()
        return self.reply(404, {"error": "not found"})

    def do_POST(self):
        if not self.host_ok():
            return self.reply(403, {"error": "host not allowed"})
        # a custom header a cross-site page cannot send without a preflight this server never answers
        if self.headers.get("X-Island") != "1":
            return self.reply(403, {"error": "missing X-Island header"})
        u = urllib.parse.urlparse(self.path)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 65536)).decode("utf-8") or "{}") if n else {}
        except ValueError:
            return self.reply(400, {"error": "bad json"})
        if u.path == "/api/run":
            if not self.cfg.endpoints:
                return self.reply(400, {"error": "no endpoint: start the server with --endpoint to build (it is showing records only)"})
            task = str(body.get("task") or DEMO_TASK).strip()[:2000]
            try:
                n = int(body.get("n") or self.cfg.n)
            except (TypeError, ValueError):
                n = self.cfg.n
            n = max(1, min(128, n))
            run = start_run(self.cfg, task, n)
            if run is None:
                return self.reply(409, {"error": "a run is already going"})
            print("run %s: %d buildings: %s" % (run.id, n, task[:80]), flush=True)
            return self.reply(200, {"id": run.id})
        if u.path == "/api/stop":
            r = STATE["run"]
            if r and not r.done:
                r.cut_all()
            return self.reply(200, {"ok": True})
        return self.reply(404, {"error": "not found"})

    def events(self):
        """Server-sent events: the current run from its start, then live; a new run starts over with a 'run' event."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        rid, i = None, 0
        try:
            self.wfile.write(b"retry: 2000\n\n")
            self.wfile.flush()
            while True:
                with COND:
                    deadline = time.time() + 15
                    while True:
                        r = STATE["run"]
                        if r is not None and (r.id != rid or i < len(r.events)):
                            break
                        left = deadline - time.time()
                        if left <= 0:
                            break
                        COND.wait(left)
                    r = STATE["run"]
                    batch = None
                    if r is not None and r.id != rid:
                        # a page that joins mid-run (or after it) gets the run so far without the thinking ticks
                        # it no longer needs: only the last one of each stream
                        rid, evs = r.id, r.events[:]
                        i = len(evs)
                        last = {}
                        for k, e in enumerate(evs):
                            if e["k"] == "tk":
                                last[e["p"]] = k
                        keep = set(last.values())
                        batch = [e for k, e in enumerate(evs) if e["k"] != "tk" or k in keep]
                    elif r is not None and i < len(r.events):
                        batch = r.events[i:i + 4000]
                        i += len(batch)
                if batch:
                    self.wfile.write(("data: " + json.dumps(batch, ensure_ascii=False, separators=(",", ":")) + "\n\n").encode())
                else:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
                time.sleep(.08)       # let a few events gather into one message
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return


# ---------------------------------------------------------------- check, headless, main
def check(cfg):
    ok = True
    for e in cfg.endpoints:
        t = time.time()
        try:
            b = e.body([{"role": "user", "content": "Say OK."}], 16)
            b["stream"] = False
            b.pop("stream_options", None)
            req = urllib.request.Request(e.url + "/chat/completions", data=json.dumps(b).encode(), headers=dict(e.headers(), Accept="application/json"), method="POST")
            with urllib.request.urlopen(req, timeout=120) as r:
                j = json.loads(r.read().decode("utf-8", "replace"))
            print("  ok   %-28s %s  (%.1f s, %s tokens)" % (e.name, e.url, time.time() - t, (j.get("usage") or {}).get("completion_tokens", "?")))
        except urllib.error.HTTPError as x:
            ok = False
            print("  FAIL %-28s %s  HTTP %d %s" % (e.name, e.url, x.code, (x.read().decode("utf-8", "replace") if x.fp else "")[:200]))
        except Exception as x:
            ok = False
            print("  FAIL %-28s %s  %s" % (e.name, e.url, x))
    return ok


def parse_args(argv):
    a = argparse.ArgumentParser(description="ISLAND: a city on a floating island, built live by many model streams at once.",
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="examples:\n"
                                       "  python3 island.py --endpoint http://localhost:8000/v1 --slots 32\n"
                                       "  python3 island.py --endpoint http://gpu1:8000/v1 --endpoint http://gpu2:8000/v1 --slots 48\n"
                                       "  python3 island.py --config endpoints.json\n"
                                       "  python3 island.py                      (no endpoint: show and replay records only)")
    a.add_argument("--endpoint", action="append", default=[], metavar="URL", help="an OpenAI-compatible base URL, e.g. http://localhost:8000/v1 (repeat for more)")
    a.add_argument("--config", help="a JSON file: a list of endpoints, each {url, model, slots, effort, effort_as, api_key_env, extra, name, max_tokens}")
    a.add_argument("--model", help="the model name to send (default: the first one the endpoint's /models lists)")
    a.add_argument("--slots", type=int, default=8, help="calls at once per endpoint (default 8; set it to what the server batches, e.g. vLLM --max-num-seqs)")
    a.add_argument("--effort", default="medium", help="reasoning effort to ask for: low, medium, high ... or off to send nothing (default medium)")
    a.add_argument("--effort-as", default="kwargs", choices=["kwargs", "top", "both"], help="kwargs = chat_template_kwargs.reasoning_effort (vLLM, SGLang, llama.cpp); top = a top-level reasoning_effort (OpenAI-style APIs); both")
    a.add_argument("--extra", type=json.loads, default=None, help='JSON merged into every request, e.g. \'{"temperature":0.7}\' or \'{"chat_template_kwargs":{"enable_thinking":true}}\'')
    a.add_argument("--api-key-env", help="the name of an environment variable holding the API key (sent only to these endpoints, never to the page)")
    a.add_argument("--max-tokens", type=int, default=24000, help="token limit for each building (default 24000)")
    a.add_argument("--lead-tokens", type=int, default=32000, help="token limit for the lead's plan (default 32000)")
    a.add_argument("--lead", type=int, default=1, help="which endpoint writes the plan, counting from 1 (default 1)")
    a.add_argument("--stall", type=int, default=STALL_S, help="drop a call that sends nothing for this many seconds (default %d)" % STALL_S)
    a.add_argument("--task", default=DEMO_TASK, help="the island to build (the page can change it)")
    a.add_argument("--n", type=int, default=32, help="buildings, 1 to 128 (the page can change it; default 32)")
    a.add_argument("--run", action="store_true", help="start a run at once (watch it at the address shown)")
    a.add_argument("--quit-when-done", action="store_true", help="with --run: exit when the run ends")
    a.add_argument("--check", action="store_true", help="send each endpoint one tiny request and exit")
    a.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1; 0.0.0.0 lets other devices on your network watch AND start runs)")
    a.add_argument("--port", type=int, default=8765)
    a.add_argument("--allow-host", action="append", default=[], help="a host name the page may be opened by, besides localhost and IP addresses")
    a.add_argument("--records", default=os.path.join(os.getcwd(), "records"), help="where runs are saved (default ./records)")
    a.add_argument("--open", action="store_true", help="open the page in your browser")
    return a.parse_args(argv)


def main(argv=None):
    args = parse_args(argv if argv is not None else sys.argv[1:])
    specs = [{"url": u} for u in args.endpoint]
    if args.config:
        with open(args.config, encoding="utf-8") as f:
            j = json.load(f)
        specs += j if isinstance(j, list) else j.get("endpoints", [])
    eps = [Endpoint(i, d, args) for i, d in enumerate(specs)]
    for e in eps:
        e.detect()
    names = {}
    for e in eps:
        if not e.name:
            e.name = e.model if len(eps) == 1 else "%s #%d" % (e.model, e.i + 1)
        if e.name in names:
            e.name += " #%d" % (e.i + 1)
        names[e.name] = 1
    args.endpoints = eps
    args.lead = max(0, min(len(eps) - 1, args.lead - 1)) if eps else 0
    args.n = max(1, min(128, args.n))
    args.allow_host = [h.lower() for h in args.allow_host]
    if not os.path.isfile(os.path.join(HERE, "three", "three.module.js")):
        raise SystemExit("three/three.module.js is missing next to island.py: the package is incomplete")
    print("ISLAND %s" % VERSION)
    if eps:
        for e in eps:
            print("  %-28s %-34s %3d at once  effort %s (%s)" % (e.name, e.url, e.slots, e.effort, e.effort_as))
        print("  lead: %s · %d calls at once in all" % (eps[args.lead].name, sum(e.slots for e in eps)))
    else:
        print("  no endpoint: showing and replaying records only")
    if args.check:
        sys.exit(0 if check(args) else 1)
    Handler.cfg = args
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.daemon_threads = True
    url = "http://%s:%d/" % ("127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host, args.port)
    print("  open %s" % url, flush=True)
    if args.host in ("0.0.0.0", "::"):
        print("  listening on every address: anyone who can reach this port can start runs on your endpoints", flush=True)
    if args.open:
        import webbrowser
        webbrowser.open(url)
    if args.run:
        if not eps:
            raise SystemExit("--run needs an endpoint")
        start_run(args, args.task, args.n)
        if args.quit_when_done:
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            while True:
                time.sleep(.5)
                r = STATE["run"]
                if r and r.done:
                    time.sleep(1)
                    return
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        r = STATE["run"]
        if r and not r.done:
            r.cut_all()
        print("\nbye")


if __name__ == "__main__":
    main()
