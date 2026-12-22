"""Export a puzzle to printable HTML (puzzle + solution) and .ipuz."""

from __future__ import annotations

import html
import json
from pathlib import Path

from .grid import EMPTY, Grid

ROOT = Path(__file__).resolve().parent.parent
EXPORTS = ROOT / "exports"


def art_sets(puzzle: dict):
    art = puzzle.get("art") or {}
    conv = lambda xs: {tuple(int(v) for v in k.split(",")) for k in xs}
    return conv(art.get("shaded", [])), conv(art.get("outline", []))


def outline_edges(region: set, r: int, c: int) -> str:
    """Which sides (T R B L) of cell (r, c) lie on the contour of `region`."""
    if (r, c) not in region:
        return ""
    return "".join(side for side, (dr, dc) in (("T", (-1, 0)), ("R", (0, 1)), ("B", (1, 0)), ("L", (0, -1)))
                   if (r + dr, c + dc) not in region)


def numbering(grid: Grid) -> dict[tuple[int, int], int]:
    return {s.cells[0]: s.number for s in grid.slots}


def clue_lists(puzzle: dict, grid: Grid):
    clues = puzzle.get("clues", {})
    across, down = [], []
    for s in grid.slots:
        c = clues.get(s.key, {})
        text = c.get("text", "") if isinstance(c, dict) else str(c)
        (across if s.direction == "A" else down).append((s.number, text, grid.slot_pattern(s)))
    return across, down


def _grid_html(grid: Grid, solution: bool, puzzle: dict | None = None) -> str:
    nums = numbering(grid)
    shaded, region = art_sets(puzzle or {})
    col = (puzzle or {}).get("art", {}).get("outline_color") or "#1e8449"
    side_css = {"T": "border-top", "R": "border-right", "B": "border-bottom", "L": "border-left"}
    rows = []
    for r in range(grid.height):
        tds = []
        for c in range(grid.width):
            ch = grid.cells[r][c]
            style = "".join(f"{side_css[e]}:var(--ow,4px) solid {col};" for e in outline_edges(region, r, c))
            style = f' style="{style}"' if style else ""
            if ch == "#":
                tds.append(f'<td class="blk"{style}></td>')
                continue
            n = nums.get((r, c))
            num = f'<span class="n">{n}</span>' if n else ""
            letter = f'<span class="l">{ch if ch != EMPTY else ""}</span>' if solution else ""
            cls = ' class="sh"' if (r, c) in shaded else ""
            tds.append(f"<td{cls}{style}>{num}{letter}</td>")
        rows.append("<tr>" + "".join(tds) + "</tr>")
    return '<table class="grid">' + "".join(rows) + "</table>"


def qr_svg(url: str) -> str:
    """Inline SVG QR code for `url` (vector, prints crisp at any size)."""
    import io
    import qrcode
    import qrcode.image.svg
    img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, border=2,
                      error_correction=qrcode.constants.ERROR_CORRECT_M)
    buf = io.BytesIO()
    img.save(buf)
    svg = buf.getvalue().decode()
    svg = svg[svg.index("<svg"):]
    return svg.replace('width="', 'data-w="', 1).replace('height="', 'data-h="', 1)


def to_html(puzzle: dict) -> str:
    """Print layout in newspaper style: big grid on top, clues in narrow ruled columns
    flowing underneath and onto the next page, solution on its own page."""
    grid = Grid.parse(puzzle["rows"])
    across, down = clue_lists(puzzle, grid)
    title = html.escape(puzzle.get("title") or "Kreuzworträtsel")
    author = html.escape(puzzle.get("author") or "")
    note = html.escape(puzzle.get("note") or "")

    def cl(items):
        def fmt(t):  # keep blanks glued to their neighbour word
            return html.escape(t).replace(" ___", "&nbsp;___").replace("___ ", "___&nbsp;") or "…"
        return "".join(f"<li><b>{n}</b><span>{fmt(t)}</span></li>" for n, t, _ in items)

    # page geometry (mm): portrait A4 up to 24 columns, landscape beyond
    wide = grid.width > 24
    page_w, page_h, margin = (297, 210, 10) if wide else (210, 297, 12)
    avail = page_w - 2 * margin
    cell = min(10.0, int(avail / grid.width * 10) / 10)         # 17×17 → 10 mm, 21×21 → 8.8 mm
    sol_cell = min(6.0, cell)
    ncols = 5 if wide else 4
    dense = len(across) + len(down) > 120                         # e.g. 21×21 with 154 clues
    clue_pt, li_mm = (8.2, 0.75) if dense else (8.6, 1.1)
    css = f"""
    @page {{ size: A4{' landscape' if wide else ''}; margin: {margin}mm; }}
    * {{ box-sizing: border-box; }}
    html {{ -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
    body {{ margin: 0; color: #111; font-family: 'Helvetica Neue', Helvetica, Arial, sans-serif; }}
    header {{ display: flex; justify-content: space-between; align-items: flex-end; gap: 6mm;
              border-bottom: 0.6mm solid #111; padding-bottom: 1.5mm; margin-bottom: 4mm; }}
    h1 {{ font: 700 22pt/1 Georgia, 'Times New Roman', serif; margin: 0; letter-spacing: -0.01em; }}
    .meta {{ font: italic 10pt/1.3 Georgia, serif; color: #333; margin-top: 1.5mm; }}
    .gridwrap {{ display: flex; justify-content: center; }}
    table.grid {{ border-collapse: collapse; border: 0.7mm solid #111; --ow: 0.9mm; }}
    table.grid td {{ width: {cell}mm; height: {cell}mm; border: 0.25mm solid #222; position: relative;
                     padding: 0; vertical-align: top; }}
    table.grid td.blk {{ background: #111; }}
    table.grid td.sh {{ background: #adadad; }}
    .n {{ position: absolute; top: 0.3mm; left: 0.5mm; font: {max(5.5, cell * 0.68):.1f}pt/1 Arial, sans-serif; }}
    .l {{ display: flex; align-items: center; justify-content: center; height: 100%;
          font: 700 {cell * 1.45:.1f}pt/1 Arial, sans-serif; padding-top: 0.6mm; }}
    .clues {{ columns: {ncols}; column-gap: 4.5mm; column-rule: 0.2mm solid #999; margin-top: 5mm;
              font-size: {clue_pt}pt; line-height: 1.22; }}
    .clues h2 {{ font: 700 9pt/1 Arial, sans-serif; letter-spacing: .12em; margin: 0 0 1.6mm;
                 break-after: avoid; }}
    .clues h2.d {{ margin-top: 3mm; }}
    .clues ul {{ list-style: none; padding: 0; margin: 0; }}
    .clues li {{ display: flex; gap: 1.4mm; margin: 0 0 {li_mm}mm; break-inside: avoid; }}
    .clues li b {{ flex: none; width: 5.2mm; text-align: right; }}
    .hint {{ font-size: 7.5pt; color: #555; margin-top: 2.5mm; break-inside: avoid; }}
    .qr {{ display: flex; gap: 2.5mm; align-items: center; text-align: right; font-size: 7.5pt;
           line-height: 1.3; color: #444; }}
    .qr svg {{ width: 17mm; height: 17mm; flex: none; }}
    .qr b {{ color: #111; font-size: 8.5pt; }}
    .sol {{ break-before: page; }}
    .sol h1 {{ font-size: 16pt; margin-bottom: 4mm; }}
    .sol table.grid td {{ width: {sol_cell}mm; height: {sol_cell}mm; }}
    .sol .n {{ font-size: {max(4.5, sol_cell * 0.6):.1f}pt; }}
    .sol .l {{ font-size: {sol_cell * 1.5:.1f}pt; }}
    @media screen {{ body {{ max-width: {avail}mm; margin: 8mm auto; }} .gridwrap {{ overflow-x: auto; }} }}
    """
    url = puzzle.get("play_url") or ""
    short = html.escape(url.split("://", 1)[-1])
    qr = (f'<div class="qr"><div><b>Online lösen</b><br>QR-Code scannen oder<br>'
          f'{short.replace("/", "/<wbr>")}</div>{qr_svg(url)}</div>') if url else ""
    meta = " · ".join(x for x in (f"von {author}" if author else "", note) if x)
    body = f"""
    <header><div><h1>{title}</h1>{f'<div class="meta">{meta}</div>' if meta else ''}</div>{qr}</header>
    <div class="gridwrap">{_grid_html(grid, False, puzzle)}</div>
    <div class="clues">
      <h2>WAAGERECHT</h2><ul>{cl(across)}</ul>
      <h2 class="d">SENKRECHT</h2><ul>{cl(down)}</ul>
      <p class="hint">Umlaute werden ausgeschrieben: Ä = AE, Ö = OE, Ü = UE, ß = SS.</p>
    </div>
    <section class="sol"><h1>{title} · Lösung</h1>
    <div class="gridwrap">{_grid_html(grid, True, puzzle)}</div></section>
    """
    return f"<!doctype html><html lang='de'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'><title>{title}</title><style>{css}</style></head><body>{body}</body></html>"


def to_ipuz(puzzle: dict) -> dict:
    grid = Grid.parse(puzzle["rows"])
    nums = numbering(grid)
    across, down = clue_lists(puzzle, grid)
    shaded, region = art_sets(puzzle)

    def cell(r, c, ch):
        v = "#" if ch == "#" else nums.get((r, c), 0)
        style = {}
        if (r, c) in shaded:
            style["color"] = "D4D4D4"
        bars = outline_edges(region, r, c)
        if bars:
            style["barred"] = bars
        return {"cell": v, "style": style} if style else v
    return {
        "version": "http://ipuz.org/v2",
        "kind": ["http://ipuz.org/crossword#1"],
        "title": puzzle.get("title", ""),
        "author": puzzle.get("author", ""),
        "notes": puzzle.get("note", ""),
        "dimensions": {"width": grid.width, "height": grid.height},
        "puzzle": [[cell(r, c, ch) for c, ch in enumerate(row)]
                   for r, row in enumerate(grid.cells)],
        "solution": [[("#" if ch == "#" else (None if ch == EMPTY else ch)) for ch in row]
                     for row in grid.cells],
        "clues": {"Across": [[n, t] for n, t, _ in across], "Down": [[n, t] for n, t, _ in down]},
    }


def export(puzzle: dict, name: str) -> list[str]:
    """Writes <name>.html (print), <name>_spielen.html (play in browser), <name>.ipuz."""
    EXPORTS.mkdir(exist_ok=True)
    p_html = EXPORTS / f"{name}.html"
    p_ipuz = EXPORTS / f"{name}.ipuz"
    p_html.write_text(to_html(puzzle), encoding="utf-8")
    p_ipuz.write_text(json.dumps(to_ipuz(puzzle), ensure_ascii=False, indent=1), encoding="utf-8")
    p_play = EXPORTS / f"{name}_spielen.html"
    p_play.write_text(to_play_html(puzzle), encoding="utf-8")
    return [str(p_html), str(p_play), str(p_ipuz)]


# ---------------- standalone playable page ----------------

def to_play_html(puzzle: dict) -> str:
    import base64
    grid = Grid.parse(puzzle["rows"])
    across, down = clue_lists(puzzle, grid)
    data = {
        "title": puzzle.get("title") or "Kreuzworträtsel",
        "author": puzzle.get("author", ""), "note": puzzle.get("note", ""),
        "rows": grid.rows(),
        "art": puzzle.get("art") or {},
        "clues": {"A": [[n, t] for n, t, _ in across], "D": [[n, t] for n, t, _ in down]},
    }
    blob = base64.b64encode(json.dumps(data, ensure_ascii=False).encode()).decode()
    return (PLAY_TEMPLATE.replace("__DATA__", blob)
            .replace("__TITLE__", html.escape(data["title"])))


PLAY_TEMPLATE = r"""<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title><link rel="icon" href="data:,">
<style>
:root{--c:min(38px,calc((100vw - 24px)/var(--w)));--sel:#ffd84d;--slot:#cfe3ff}
*{box-sizing:border-box}body{margin:0;font:15px/1.45 Georgia,serif;background:#f7f4ee;color:#1b1b1b}
.wrap{max-width:1100px;margin:0 auto;padding:16px}
h1{margin:0;font-size:28px}.by{font-style:italic;margin:2px 0 6px}.note{margin:0 0 10px}
.bar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:8px 0;font-family:system-ui,sans-serif;font-size:14px}
button{font:inherit;padding:5px 10px;border:1px solid #bbb;background:#fff;border-radius:5px;cursor:pointer}
#cur{background:#e9f1ff;padding:8px 10px;border-radius:6px;font-family:system-ui,sans-serif;min-height:38px;margin-bottom:8px}
.main{display:flex;gap:20px;align-items:flex-start;flex-wrap:wrap}
#g{display:inline-grid;grid-template-columns:repeat(var(--w),var(--c));gap:1px;background:#111;border:2px solid #111;touch-action:manipulation}
.q{width:var(--c);height:var(--c);background:#fff;position:relative;cursor:pointer;font-family:system-ui,sans-serif}
.q.b{background:#111}.q.sh{background:#d4d4d4}.q.s{background:var(--slot)}.q.x{background:var(--sel)}
.q .n{position:absolute;top:1px;left:2px;font-size:calc(var(--c)*.26);color:#333}
.q .l{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;font-weight:600;font-size:calc(var(--c)*.56)}
.q.bad .l{color:#d0302a}.q.rev .l{color:#2a62c9}
.clues{flex:1;min-width:280px;display:grid;grid-template-columns:1fr 1fr;gap:16px;max-height:80vh;overflow:auto}
.clues h2{font:600 13px system-ui;letter-spacing:.08em;text-transform:uppercase;margin:0 0 6px}
.clues li{list-style:none;padding:3px 6px;border-radius:4px;cursor:pointer}.clues ul{padding:0;margin:0}
.clues li.on{background:var(--slot)}.clues li.done{color:#999}
#win{display:none;position:fixed;inset:0;background:#0007;align-items:center;justify-content:center}
#win div{background:#fff;padding:30px 40px;border-radius:12px;text-align:center;font-size:22px}
#kb{position:absolute;opacity:0;left:-1000px}
@media(max-width:700px){.clues{grid-template-columns:1fr;max-height:none}}
</style></head><body><div class="wrap">
<h1 id="t"></h1><p class="by" id="a"></p><p class="note" id="nt"></p>
<div class="bar"><span id="time">0:00</span>
<button id="chk">Prüfen</button><button id="revw">Wort aufdecken</button><button id="reva">Alles aufdecken</button><button id="clr">Leeren</button>
<span style="color:#666">Ä = AE · Ö = OE · Ü = UE · ß = SS</span></div>
<div id="cur"></div>
<div class="main"><div id="g"></div>
<div class="clues"><div><h2>Waagerecht</h2><ul id="ca"></ul></div><div><h2>Senkrecht</h2><ul id="cd"></ul></div></div></div>
<input id="kb" autocomplete="off" autocapitalize="characters">
</div><div id="win"><div>Gelöst!<br><small id="wt"></small></div></div>
<script>
const D=JSON.parse(new TextDecoder().decode(Uint8Array.from(atob("__DATA__"),c=>c.charCodeAt(0))));
const H=D.rows.length,W=D.rows[0].length,SOL=D.rows.map(r=>r.split(''));
const SH=new Set((D.art&&D.art.shaded)||[]),RG=new Set((D.art&&D.art.outline)||[]),OC=(D.art&&D.art.outline_color)||'#1e8449';
function edges(r,c){if(!RG.has(r+','+c))return '';const s=[];if(!RG.has((r-1)+','+c))s.push('inset 0 4px 0 '+OC);if(!RG.has(r+','+(c+1)))s.push('inset -4px 0 0 '+OC);if(!RG.has((r+1)+','+c))s.push('inset 0 -4px 0 '+OC);if(!RG.has(r+','+(c-1)))s.push('inset 4px 0 0 '+OC);return s.length?` style="box-shadow:${s.join(',')}"`:''}
const KEY='xw-play-'+D.title;
let st=JSON.parse(localStorage.getItem(KEY)||'null')||{g:SOL.map(r=>r.map(c=>c==='#'?'#':'')),t:0,rev:[]};
let sel={r:0,c:0,d:'A'},bad=new Set(),done=false;
document.documentElement.style.setProperty('--w',W);
t.textContent=D.title;a.textContent=D.author?'von '+D.author:'';nt.textContent=D.note||'';
const B=(r,c)=>SOL[r][c]==='#';const slots=[];let n=0;const num={};
for(let r=0;r<H;r++)for(let c=0;c<W;c++){if(B(r,c))continue;
 const sa=(c==0||B(r,c-1))&&c+1<W&&!B(r,c+1),sd=(r==0||B(r-1,c))&&r+1<H&&!B(r+1,c);if(!sa&&!sd)continue;n++;num[r+','+c]=n;
 if(sa){const cl=[];for(let x=c;x<W&&!B(r,x);x++)cl.push([r,x]);slots.push({n,d:'A',cl})}
 if(sd){const cl=[];for(let y=r;y<H&&!B(y,c);y++)cl.push([y,c]);slots.push({n,d:'D',cl})}}
const clue={};for(const d of['A','D'])for(const[k,v]of D.clues[d])clue[k+d]=v;
const slotOf=(r,c,d)=>slots.find(s=>s.d===d&&s.cl.some(([y,x])=>y===r&&x===c));
while(B(sel.r,sel.c)){sel.c++;if(sel.c>=W){sel.c=0;sel.r++}}
function save(){localStorage.setItem(KEY,JSON.stringify(st))}
function render(){const cur=slotOf(sel.r,sel.c,sel.d);const inS=new Set(cur?cur.cl.map(x=>x+''):[]);let h='';
 for(let r=0;r<H;r++)for(let c=0;c<W;c++){if(B(r,c)){h+=`<div class="q b"${edges(r,c)}></div>`;continue}
  let k='q'+(SH.has(r+','+c)?' sh':'')+(r===sel.r&&c===sel.c?' x':inS.has(r+','+c)?' s':'')+(bad.has(r+','+c)?' bad':'')+(st.rev.includes(r+','+c)?' rev':'');
  h+=`<div class="${k}" data-r=${r} data-c=${c}${edges(r,c)}>${num[r+','+c]?`<span class=n>${num[r+','+c]}</span>`:''}<span class=l>${st.g[r][c]}</span></div>`}
 g.innerHTML=h;
 for(const[d,el]of[['A',ca],['D',cd]])el.innerHTML=slots.filter(s=>s.d===d).map(s=>`<li data-k="${s.n+d}" class="${cur&&cur.n===s.n&&cur.d===d?'on':''} ${s.cl.every(([y,x])=>st.g[y][x])?'done':''}"><b>${s.n}</b> ${esc(clue[s.n+d]||'')}</li>`).join('');
 cur&&(document.getElementById('cur').innerHTML=`<b>${cur.n} ${cur.d==='A'?'waagerecht':'senkrecht'}</b> · ${esc(clue[cur.n+cur.d]||'')}`);
 const on=document.querySelector('.clues li.on');on&&innerWidth>700&&on.scrollIntoView({block:'nearest'})}
const esc=s=>s.replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
function adv(back){const s=slotOf(sel.r,sel.c,sel.d);if(!s)return;const i=s.cl.findIndex(([y,x])=>y===sel.r&&x===sel.c)+(back?-1:1);if(i>=0&&i<s.cl.length)[sel.r,sel.c]=s.cl[i]}
function put(ch){if(done)return;const m={'Ä':'AE','Ö':'OE','Ü':'UE','ß':'SS'};for(const x of(m[ch]||ch)){st.g[sel.r][sel.c]=x;bad.delete(sel.r+','+sel.c);adv(false)}save();render();win()}
function mv(dr,dc){let r=sel.r,c=sel.c;for(let t=0;t<H*W;t++){if(dc){c+=dc;if(c>=W){c=0;r=(r+1)%H}else if(c<0){c=W-1;r=(r-1+H)%H}}else{r+=dr;if(r>=H){r=0;c=(c+1)%W}else if(r<0){r=H-1;c=(c-1+W)%W}}if(!B(r,c)){sel.r=r;sel.c=c;render();return}}}
function jumpWord(delta){const ord=[...slots.filter(s=>s.d==='A'),...slots.filter(s=>s.d==='D')];if(!ord.length)return;const cur=slotOf(sel.r,sel.c,sel.d),idx=cur?ord.indexOf(cur):-1,nx=ord[(idx+delta+ord.length)%ord.length];sel.d=nx.d;const emp=nx.cl.find(([y,x])=>!st.g[y][x]);[sel.r,sel.c]=emp||nx.cl[0];render()}
function key(k,sh){
 if(k==='ArrowLeft'||k==='ArrowRight'){if(sel.d!=='A'){sel.d='A';render()}else mv(0,k==='ArrowLeft'?-1:1)}
 else if(k==='ArrowUp'||k==='ArrowDown'){if(sel.d!=='D'){sel.d='D';render()}else mv(k==='ArrowUp'?-1:1,0)}
 else if(k==='Tab'||k==='Enter'){jumpWord(sh?-1:1)}
 else if(k===' '){sel.d=sel.d==='A'?'D':'A';render()}
 else if(k==='Backspace'){if(!st.g[sel.r][sel.c])adv(true);st.g[sel.r][sel.c]='';save();render()}
 else if(/^[a-zäöüß]$/i.test(k))put(k==='ß'?'ß':k.toUpperCase());else return false;return true}
document.addEventListener('keydown',e=>{if(e.metaKey||e.ctrlKey||e.altKey)return;if(key(e.key,e.shiftKey))e.preventDefault()});
kb.addEventListener('input',()=>{for(const ch of kb.value)key(ch);kb.value=''});
g.addEventListener('click',e=>{const q=e.target.closest('.q');if(!q||q.classList.contains('b'))return;const r=+q.dataset.r,c=+q.dataset.c;
 if(r===sel.r&&c===sel.c)sel.d=sel.d==='A'?'D':'A';else{sel.r=r;sel.c=c;if(!slotOf(r,c,sel.d))sel.d=sel.d==='A'?'D':'A'}render();kb.focus({preventScroll:true})});
document.querySelector('.clues').addEventListener('click',e=>{const li=e.target.closest('li');if(!li)return;const s=slots.find(s=>s.n+s.d===li.dataset.k);[sel.r,sel.c]=s.cl[0];sel.d=s.d;render()});
chk.onclick=()=>{bad=new Set();for(let r=0;r<H;r++)for(let c=0;c<W;c++)if(st.g[r][c]&&st.g[r][c]!==SOL[r][c])bad.add(r+','+c);render()};
function reveal(cells){for(const[r,c]of cells){if(st.g[r][c]!==SOL[r][c]){st.g[r][c]=SOL[r][c];st.rev.push(r+','+c)}}save();render();win()}
revw.onclick=()=>{const s=slotOf(sel.r,sel.c,sel.d);s&&reveal(s.cl)};
reva.onclick=()=>{if(confirmReveal())reveal(slots.flatMap(s=>s.cl))};
let armed=0;function confirmReveal(){if(Date.now()-armed<3000)return true;armed=Date.now();reva.textContent='Sicher? Nochmal klicken';setTimeout(()=>reva.textContent='Alles aufdecken',3000);return false}
clr.onclick=()=>{st={g:SOL.map(r=>r.map(c=>c==='#'?'#':'')),t:st.t,rev:[]};bad=new Set();done=false;save();render()};
function win(){if(done)return;for(let r=0;r<H;r++)for(let c=0;c<W;c++)if(!B(r,c)&&st.g[r][c]!==SOL[r][c])return;done=true;wt.textContent='Zeit: '+fmt(st.t);document.getElementById('win').style.display='flex'}
document.getElementById('win').onclick=()=>document.getElementById('win').style.display='none';
const fmt=s=>Math.floor(s/60)+':'+String(s%60).padStart(2,'0');
setInterval(()=>{if(!done&&document.visibilityState==='visible'){st.t++;time.textContent=fmt(st.t);if(st.t%10==0)save()}},1000);
render();win();
</script></body></html>"""
