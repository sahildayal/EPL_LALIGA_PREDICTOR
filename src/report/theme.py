"""
Shared chrome for the public site: tokens, CSS, document head, nav and footer.

The look is "Matchday Programme": the lab laid out like a printed football
programme. Two-ink risograph art (pitch green and La Liga red) on newsprint,
wide Archivo headlines, Source Serif body text, and the arms shown as
programme player cards. It is deliberately the daytime, printed opposite of
the UCL lab's floodlit "Matchnight" site.

The illustrations sit on paper-coloured "print" panels in both themes. In
light mode the panels are a shade warmer than the page; in dark mode they read
as a programme lying on a dark desk. Text inside a print panel always uses the
print ink, never the page ink, so it stays legible in both themes.

Pure stdlib: the generator has no requirements.txt entry.
"""
from __future__ import annotations

import html

FONTS = ("https://fonts.googleapis.com/css2?"
         "family=Archivo:wdth,wght@62..125,400..900"
         "&family=Source+Serif+4:ital,opsz,wght@0,8..60,400;0,8..60,600;1,8..60,400"
         "&display=swap")

SITE_URL = "https://sahildayal.me/EPL_LALIGA_PREDICTOR/"
REPO_URL = "https://github.com/sahildayal/EPL_LALIGA_PREDICTOR"
SITE_NAME = "Divergence Lab"

#: (href, label, key). Display order of the nav.
NAV = [
    ("index.html", "Overview", "overview"),
    ("this-week.html", "This week", "week"),
    ("arms.html", "Arms", "arms"),
    ("performance.html", "Performance", "performance"),
    ("edge.html", "Edge watch", "edge"),
    ("matchweeks.html", "Matchweeks", "matchweeks"),
    ("how-it-works.html", "How it works", "how"),
]

# A programme roundel: green ring, red centre spot.
FAVICON = ("data:image/svg+xml,"
           "%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E"
           "%3Crect width='32' height='32' rx='6' fill='%23F3ECE0'/%3E"
           "%3Ccircle cx='16' cy='16' r='10' fill='none' stroke='%2300895A' stroke-width='3'/%3E"
           "%3Ccircle cx='16' cy='16' r='3.6' fill='%23E2423B'/%3E"
           "%3C/svg%3E")

CSS = r"""
:root{
  color-scheme:light;
  --ground:#FAFAF7; --ground-2:#F1F1EC;
  --card:#FFFFFF; --line:rgba(22,35,58,.13); --line-strong:rgba(22,35,58,.32);
  --ink:#16233A; --ink-2:#44506A; --ink-3:#5F6A80;
  --green:#00895A; --red:#E2423B;
  --up:#00774E; --down:#C3322B; --flat:#5F6A80;
  --arm-a:#00895A; --arm-b:#1F6FD1; --arm-c:#C86F00; --arm-d:#7A4FC2; --arm-e:#D6336C; --arm-f:#727A00; --arm-m:#16233A;
  --focus:#1F6FD1;
  /* print panels keep their own ink in both themes */
  --print:#F3ECE0; --print-ink:#16233A; --print-ink-2:#4A4F5C; --print-line:rgba(22,35,58,.16);
  --print-edge:rgba(22,35,58,.10);
}
@media (prefers-color-scheme:dark){
  :root:not([data-theme="light"]){
    color-scheme:dark;
    --ground:#131A24; --ground-2:#19222E;
    --card:#1B2532; --line:rgba(236,239,232,.12); --line-strong:rgba(236,239,232,.30);
    --ink:#ECEFE8; --ink-2:#B9C1CC; --ink-3:#8F99A7;
    --green:#3FCF8E; --red:#FF6A5F;
    --up:#45D394; --down:#FF7A70; --flat:#8F99A7;
    --arm-a:#3FCF8E; --arm-b:#6AA8FF; --arm-c:#F2A33A; --arm-d:#B590F2; --arm-e:#FF7FAE; --arm-f:#D3D84C; --arm-m:#ECEFE8;
    --focus:#6AA8FF;
    --print-edge:rgba(0,0,0,.45);
  }
}
:root[data-theme="dark"]{
  color-scheme:dark;
  --ground:#131A24; --ground-2:#19222E;
  --card:#1B2532; --line:rgba(236,239,232,.12); --line-strong:rgba(236,239,232,.30);
  --ink:#ECEFE8; --ink-2:#B9C1CC; --ink-3:#8F99A7;
  --green:#3FCF8E; --red:#FF6A5F;
  --up:#45D394; --down:#FF7A70; --flat:#8F99A7;
  --arm-a:#3FCF8E; --arm-b:#6AA8FF; --arm-c:#F2A33A; --arm-d:#B590F2; --arm-e:#FF7FAE; --arm-f:#D3D84C; --arm-m:#ECEFE8;
  --focus:#6AA8FF;
  --print-edge:rgba(0,0,0,.45);
}

*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0; background:var(--ground); color:var(--ink);
  font-family:"Source Serif 4",Georgia,serif; font-size:17px; line-height:1.6;
  -webkit-font-smoothing:antialiased}
img{max-width:100%; display:block}
a{color:inherit; text-decoration-thickness:1px; text-underline-offset:3px}
a:hover{text-decoration-thickness:2px}
p{margin:0}
:focus-visible{outline:2px solid var(--focus); outline-offset:3px; border-radius:3px}
.skip{position:absolute; left:-999px; top:8px; z-index:60; background:var(--ink); color:var(--ground);
  padding:8px 12px; border-radius:4px; font:600 15px "Archivo",sans-serif}
.skip:focus{left:12px}
.wrap{max-width:1180px; margin:0 auto; padding-inline:clamp(16px,3vw,32px)}

/* type */
.sans,h1,h2,h3,.nav,.num,table,.stat,.chip,.btn{font-family:"Archivo",ui-sans-serif,system-ui,sans-serif}
h1,h2,h3{margin:0; color:inherit; text-wrap:balance; font-weight:800}
h1{font-size:clamp(40px,6.4vw,76px); line-height:.94; font-stretch:118%; letter-spacing:-.025em}
h2{font-size:clamp(26px,3vw,34px); line-height:1.05; font-stretch:112%; letter-spacing:-.015em}
h3{font-size:20px; line-height:1.15; font-stretch:105%; letter-spacing:-.005em}
.lede{font-size:clamp(18px,1.6vw,20px); line-height:1.5; max-width:46ch}
.prose{max-width:66ch}
.prose p+p{margin-top:.9em}
.muted{color:var(--ink-3)}
.small{font-size:14.5px; line-height:1.5}
.num{font-variant-numeric:tabular-nums}

/* nav */
.nav{position:sticky; top:0; z-index:40; background:color-mix(in srgb,var(--ground) 92%,transparent);
  backdrop-filter:saturate(1.2) blur(8px); -webkit-backdrop-filter:saturate(1.2) blur(8px);
  border-bottom:1px solid var(--line)}
.nav__in{display:flex; align-items:center; gap:18px; min-height:60px}
.brand{display:flex; align-items:center; gap:10px; text-decoration:none; font-weight:800;
  font-stretch:115%; font-size:18px; letter-spacing:-.01em; white-space:nowrap; flex:none}
.brand__mark{width:26px; height:26px; flex:none}
.nav__links{display:flex; gap:2px; overflow-x:auto; scrollbar-width:none; margin-left:auto}
.nav__links::-webkit-scrollbar{display:none}
.nav__links a{position:relative; padding:8px 11px; border-radius:4px; text-decoration:none;
  font-size:15px; font-weight:600; color:var(--ink-2); white-space:nowrap}
.nav__links a:hover{color:var(--ink); background:var(--ground-2)}
.nav__links a[aria-current="page"]{color:var(--ink)}
.nav__links a[aria-current="page"]::after{content:""; position:absolute; left:11px; right:11px; bottom:2px;
  height:3px; border-radius:2px; background:var(--green)}
.theme-btn{flex:none; width:36px; height:36px; border-radius:50%; border:1px solid var(--line-strong);
  background:transparent; color:var(--ink); display:grid; place-items:center; cursor:pointer}
.theme-btn:hover{background:var(--ground-2)}
.theme-btn svg{width:18px; height:18px}
@media (max-width:900px){
  .nav__in{flex-wrap:wrap; gap:0 12px; padding-top:8px}
  .theme-btn{margin-left:auto}
  .nav__links{order:3; width:100%; margin:0 -11px; padding-bottom:4px}
}

/* print panels (cover + page headers) */
.print{background:var(--print); color:var(--print-ink); border-radius:6px; overflow:hidden;
  box-shadow:0 0 0 1px var(--print-edge)}
.print a{color:var(--print-ink)}
.cover{display:grid; grid-template-columns:minmax(0,5fr) minmax(0,7fr); margin-top:24px}
.cover__text{padding:clamp(24px,3.6vw,48px); display:flex; flex-direction:column; gap:20px; justify-content:center}
.cover h1{font-size:clamp(42px,5.4vw,68px); font-stretch:110%}
.cover__kicker{font:600 15px "Archivo",sans-serif; color:var(--print-ink-2)}
.cover__art{position:relative; min-height:100%}
.cover__art img{width:100%; height:100%; object-fit:cover; object-position:right center}
.roundel{position:absolute; right:clamp(14px,2.4vw,28px); top:clamp(14px,2.4vw,28px);
  width:clamp(104px,11vw,132px); aspect-ratio:1; border-radius:50%; background:var(--print);
  color:var(--print-ink); display:grid; place-content:center; text-align:center;
  box-shadow:0 0 0 3px var(--print), 0 0 0 5px #E2423B; font-family:"Archivo",sans-serif;
  transform:rotate(-6deg)}
.roundel__n{font-size:clamp(38px,4.4vw,52px); font-weight:900; font-stretch:80%; line-height:.9}
.roundel__l{font-size:12.5px; font-weight:700; line-height:1.15; margin-top:2px}
@media (max-width:820px){
  .cover{grid-template-columns:1fr}
  .cover__art{aspect-ratio:16/10}
}

.pagehead{display:grid; grid-template-columns:minmax(0,5fr) minmax(0,7fr); margin-top:24px}
.pagehead__text{padding:clamp(20px,3vw,36px); display:flex; flex-direction:column; gap:12px; justify-content:center}
.pagehead h1{font-size:clamp(34px,4.2vw,54px); font-stretch:104%; overflow-wrap:anywhere}
.pagehead p{color:var(--print-ink-2); max-width:38ch}
.pagehead__art img{width:100%; height:100%; object-fit:cover}
@media (max-width:820px){
  .pagehead{grid-template-columns:1fr}
  .pagehead__art{order:-1; aspect-ratio:2.2/1}
}

/* sections */
section{margin-top:clamp(44px,6vw,72px)}
.sec-head{display:flex; flex-wrap:wrap; align-items:baseline; justify-content:space-between; gap:8px 24px;
  margin-bottom:18px; padding-top:14px; border-top:3px solid var(--ink)}
.sec-head p{color:var(--ink-3); font-size:15.5px; max-width:60ch}
.sec-head a{font:600 15px "Archivo",sans-serif}

/* verdict */
.verdict{display:grid; grid-template-columns:auto 1fr; gap:6px 28px; align-items:center;
  padding:22px 0; border-bottom:1px solid var(--line)}
.verdict__q{font:600 16px "Archivo",sans-serif; color:var(--ink-2); grid-column:1/-1}
.verdict__a{font:900 clamp(48px,7vw,88px)/.9 "Archivo",sans-serif; font-stretch:72%; letter-spacing:-.01em}
.verdict__why{max-width:58ch; color:var(--ink-2)}
@media (max-width:640px){ .verdict{grid-template-columns:1fr} }

/* stats */
.stats{display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:0;
  border-top:1px solid var(--line); border-bottom:1px solid var(--line)}
.stat{padding:16px 18px 16px 0}
.stat+.stat{padding-left:18px; border-left:1px solid var(--line)}
.stat__k{font-size:14px; font-weight:600; color:var(--ink-3)}
.stat__v{font-size:clamp(28px,3vw,36px); font-weight:800; font-stretch:80%; line-height:1.1;
  font-variant-numeric:tabular-nums; margin-top:2px}
.stat__n{font-size:13.5px; color:var(--ink-3); margin-top:2px; line-height:1.4}
@media (max-width:560px){
  .stat+.stat{padding-left:0; border-left:0; border-top:1px solid var(--line)}
}

.up{color:var(--up)} .down{color:var(--down)} .flat{color:var(--flat)}

/* team sheet: programme player cards */
.sheet{display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:12px}
@media (max-width:1080px){ .sheet{grid-template-columns:repeat(3,minmax(0,1fr))} }
@media (max-width:600px){ .sheet{grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px} }
.card{position:relative; background:var(--card); border:1px solid var(--line); border-radius:6px;
  overflow:hidden; display:flex; flex-direction:column; text-decoration:none}
.card__art{background:var(--print); aspect-ratio:1; border-bottom:4px solid var(--arm)}
.card__art img{width:100%; height:100%; object-fit:cover}
.card__tag{position:absolute; left:10px; top:10px; width:34px; height:34px; border-radius:50%;
  background:var(--arm); color:#fff; display:grid; place-items:center;
  font:800 17px "Archivo",sans-serif; box-shadow:0 0 0 3px var(--print)}
.card__body{padding:12px 14px 14px; display:flex; flex-direction:column; gap:2px; flex:1}
.card__name{font:800 19px/1.15 "Archivo",sans-serif; font-stretch:108%}
.card__rule{font:500 14px/1.35 "Archivo",sans-serif; color:var(--ink-3)}
.card__nums{display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-top:auto; padding-top:12px}
.card__k{font:600 12.5px "Archivo",sans-serif; color:var(--ink-3)}
.card__v{font:800 20px/1.1 "Archivo",sans-serif; font-stretch:82%; font-variant-numeric:tabular-nums}
a.card:hover{border-color:var(--line-strong)}
a.card:hover .card__name{text-decoration:underline; text-decoration-thickness:2px; text-underline-offset:3px}
.card--market{border-style:dashed; grid-column:span 2; flex-direction:row}
.card--market .card__art{flex:0 0 50%; aspect-ratio:auto; border-bottom:0; border-right:4px solid var(--arm)}
@media (min-width:601px) and (max-width:1080px){ .card--market{grid-column:1/-1} .card--market .card__art{flex-basis:33%} }
.arm-a{--arm:var(--arm-a)} .arm-b{--arm:var(--arm-b)} .arm-c{--arm:var(--arm-c)}
.arm-d{--arm:var(--arm-d)} .arm-e{--arm:var(--arm-e)} .arm-f{--arm:var(--arm-f)} .arm-m{--arm:var(--arm-m)}

/* arm chip used in tables */
.chip{display:inline-flex; align-items:center; gap:8px; font-weight:700}
.chip i{width:22px; height:22px; border-radius:50%; background:var(--arm); color:#fff; font-style:normal;
  display:grid; place-items:center; font-size:12px; font-weight:800; flex:none}
:root[data-theme="dark"] .chip i, :root[data-theme="dark"] .card__tag{color:#131A24}
@media (prefers-color-scheme:dark){
  :root:not([data-theme="light"]) .chip i, :root:not([data-theme="light"]) .card__tag{color:#131A24}
}

/* tables */
.scroller{overflow-x:auto; -webkit-overflow-scrolling:touch}
table{border-collapse:collapse; width:100%; font-size:15px; font-variant-numeric:tabular-nums}
th{text-align:left; font-size:13.5px; font-weight:600; color:var(--ink-3); padding:10px 12px;
  border-bottom:2px solid var(--ink); white-space:nowrap; vertical-align:bottom}
td{padding:11px 12px; border-bottom:1px solid var(--line); white-space:nowrap}
th:first-child,td:first-child{padding-left:0}
td.wrapcell{white-space:normal; min-width:240px}
th.r,td.r{text-align:right}
th button{all:unset; cursor:pointer; display:inline-flex; gap:4px; align-items:center}
th button:focus-visible{outline:2px solid var(--focus); outline-offset:2px}
th[aria-sort] button::after{content:""; border:4px solid transparent; margin-top:2px}
th[aria-sort="descending"] button::after{border-top-color:currentColor; margin-top:6px}
th[aria-sort="ascending"] button::after{border-bottom-color:currentColor; margin-top:-2px}
.tnote{font-size:14px; color:var(--ink-3); margin-top:10px; max-width:72ch}

/* charts */
.chart{width:100%; height:auto; display:block; overflow:visible}
.chart-wrap{overflow-x:auto; -webkit-overflow-scrolling:touch}
@media (max-width:700px){ .chart-wrap .chart{min-width:660px} }
.chart text{font-family:"Archivo",sans-serif}
.ax{fill:var(--ink-3); font-size:12px}
.grid-l{stroke:var(--line); stroke-width:1}
.base-l{stroke:var(--ink-3); stroke-width:1.2; stroke-dasharray:3 4}
.ref-l{stroke:var(--red); stroke-width:1.2; stroke-dasharray:6 4}
.ref-t{fill:var(--red); font-size:12.5px; font-weight:700}
.ln{fill:none; stroke-width:2.4; stroke-linejoin:round; stroke-linecap:round; stroke:var(--arm)}
.ln-lab{font-size:13px; font-weight:800; fill:var(--arm)}
.med-l{fill:none; stroke:var(--green); stroke-width:2; stroke-linejoin:round}
.dot{fill:var(--ink-3); opacity:.55} .dot--hot{fill:var(--red); opacity:1}
.clip{fill:none; stroke:var(--red); stroke-width:1.6}
.clip-t{fill:var(--ink-3); font-size:12px}
.legend{display:flex; flex-wrap:wrap; gap:6px 18px; margin-top:12px; font:500 14px "Archivo",sans-serif; color:var(--ink-2)}
.legend span{display:inline-flex; align-items:center; gap:7px}
.legend i{width:16px; height:3px; border-radius:2px; background:var(--k)}
.legend i.o{width:9px; height:9px; border-radius:50%}

/* bet lists */
.armblock{padding:18px 0; border-bottom:1px solid var(--line)}
.armblock:first-of-type{padding-top:4px}
.armblock__h{display:flex; align-items:center; gap:12px; flex-wrap:wrap; margin-bottom:6px}
.armblock__h img{width:44px; height:44px; border-radius:50%; background:var(--print);
  box-shadow:0 0 0 2px var(--arm)}
.armblock__h .sub{font:500 14px "Archivo",sans-serif; color:var(--ink-3)}
.armblock__n{margin-left:auto; font:600 14px "Archivo",sans-serif; color:var(--ink-3)}
.bet{display:grid; grid-template-columns:minmax(0,1fr) auto; gap:2px 16px; padding:10px 0;
  border-top:1px solid var(--line)}
.bet:first-of-type{border-top:0}
.bet__name{font-size:16px}
.bet__meta{font:500 13.5px "Archivo",sans-serif; color:var(--ink-3); display:flex; flex-wrap:wrap; gap:2px 14px;
  font-variant-numeric:tabular-nums}
.bet__res{font:700 15px "Archivo",sans-serif; text-align:right; font-variant-numeric:tabular-nums; align-self:center}
.pill{display:inline-block; font:600 12.5px "Archivo",sans-serif; padding:2px 8px; border-radius:3px;
  background:var(--ground-2); color:var(--ink-3)}
.empty{color:var(--ink-3); font-style:italic}
@media (max-width:560px){ .bet{grid-template-columns:1fr} .bet__res{text-align:left} }

/* arm profiles */
.profile{display:grid; grid-template-columns:240px minmax(0,1fr); gap:28px; padding:32px 0;
  border-bottom:1px solid var(--line); scroll-margin-top:80px}
.profile:first-of-type{padding-top:8px}
.profile__art{background:var(--print); border-radius:6px; overflow:hidden; aspect-ratio:1;
  border-bottom:5px solid var(--arm); align-self:start}
.profile__h{display:flex; align-items:baseline; gap:12px; flex-wrap:wrap}
.profile__rule{font:600 16px "Archivo",sans-serif; color:var(--arm); margin-top:4px}
.profile .prose{margin-top:12px}
.profile .stats{margin-top:18px}
.form{display:flex; gap:4px; flex-wrap:wrap; margin-top:14px; align-items:center}
.form__k{font:600 14px "Archivo",sans-serif; color:var(--ink-3); margin-right:6px}
.form b{width:24px; height:24px; border-radius:3px; display:grid; place-items:center;
  font:800 12px "Archivo",sans-serif; color:#fff}
.form .w{background:var(--up)} .form .l{background:var(--down)}
.extremes{display:grid; grid-template-columns:1fr 1fr; gap:14px; margin-top:16px}
.extremes div{border-left:3px solid var(--line-strong); padding-left:12px}
.extremes .k{font:600 13.5px "Archivo",sans-serif; color:var(--ink-3)}
@media (max-width:720px){
  .profile{grid-template-columns:1fr}
  .profile__art{max-width:220px}
  .extremes{grid-template-columns:1fr}
}

/* matchweek covers */
.issues{display:grid; grid-template-columns:repeat(auto-fill,minmax(180px,1fr)); gap:14px}
.issue{display:flex; flex-direction:column; gap:6px; text-decoration:none; background:var(--print);
  color:var(--print-ink); border-radius:5px; padding:16px; min-height:190px; position:relative;
  box-shadow:0 0 0 1px var(--print-edge); border-top:8px solid var(--issue,#00895A)}
.issue:nth-child(even){--issue:#E2423B}
.issue:hover{box-shadow:0 0 0 2px var(--print-ink)}
.issue__n{font:900 64px/.85 "Archivo",sans-serif; font-stretch:72%; letter-spacing:-.02em}
.issue__l{font:700 14px "Archivo",sans-serif}
.issue__d{font:500 14px "Archivo",sans-serif; color:var(--print-ink-2)}
.issue__s{margin-top:auto; font:600 14px "Archivo",sans-serif; color:var(--print-ink-2);
  font-variant-numeric:tabular-nums}
.issue--live{box-shadow:0 0 0 2px #E2423B}

/* steps + log */
.steps{list-style:none; padding:0; margin:0; display:grid; gap:0; counter-reset:s}
.steps li{display:grid; grid-template-columns:56px minmax(0,1fr); gap:16px; padding:18px 0;
  border-bottom:1px solid var(--line); counter-increment:s}
.steps li::before{content:counter(s); font:900 40px/1 "Archivo",sans-serif; font-stretch:72%; color:var(--green)}
.steps h3{margin-bottom:4px}
.log{display:grid; gap:0}
.log__row{display:grid; grid-template-columns:120px minmax(0,1fr); gap:16px; padding:16px 0;
  border-bottom:1px solid var(--line)}
.log__d{font:600 14px "Archivo",sans-serif; color:var(--ink-3); font-variant-numeric:tabular-nums}
.log__row h3{font-size:18px; margin-bottom:4px}
.log__row p{color:var(--ink-2); font-size:16px; max-width:70ch}
@media (max-width:560px){ .log__row{grid-template-columns:1fr; gap:4px} }
.glossary{display:grid; grid-template-columns:repeat(auto-fit,minmax(260px,1fr)); gap:18px 28px}
.glossary dt{font:800 17px "Archivo",sans-serif}
.glossary dd{margin:2px 0 0; color:var(--ink-2); font-size:16px}

.teasers{display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:14px}
.teaser{display:block; text-decoration:none; padding:18px 20px; border:1px solid var(--line);
  border-radius:6px; background:var(--card)}
.teaser:hover{border-color:var(--line-strong)}
.teaser h3{margin-bottom:6px}
.teaser p{color:var(--ink-2); font-size:16px}
.teaser .go{display:inline-block; margin-top:10px; font:700 15px "Archivo",sans-serif; color:var(--green)}

.crumbs{margin-top:20px; font:600 15px "Archivo",sans-serif}
.crumbs a{color:var(--ink-2)}

/* footer */
.foot{margin-top:clamp(56px,8vw,96px); padding-block:0 40px}
.foot__in{border-top:3px solid var(--ink); padding-top:22px; display:grid; grid-template-columns:minmax(0,1fr) auto; gap:16px 40px}
.foot p{font-size:15px; color:var(--ink-2); max-width:68ch}
.foot nav{display:flex; flex-wrap:wrap; gap:6px 16px; font:600 14.5px "Archivo",sans-serif; align-content:start}
.foot nav a{color:var(--ink-2)}
@media (max-width:720px){ .foot__in{grid-template-columns:1fr} }

@media (prefers-reduced-motion:no-preference){
  .roundel{animation:stamp .5s cubic-bezier(.2,.9,.3,1.3) .15s both}
  @keyframes stamp{from{opacity:0; transform:rotate(-18deg) scale(1.35)} to{opacity:1; transform:rotate(-6deg) scale(1)}}
}
@media print{ .nav,.theme-btn{display:none} }
"""

# Runs before paint, so a stored theme never flashes the other one.
THEME_BOOT = ("<script>try{var t=localStorage.getItem('dl-theme');"
              "if(t==='light'||t==='dark')document.documentElement.dataset.theme=t}catch(e){}</script>")

# Theme toggle + sortable tables (th[data-sort] inside table.sortable).
SCRIPT = r"""<script>
(function(){
  var root=document.documentElement, btn=document.querySelector('.theme-btn');
  function dark(){var t=root.dataset.theme; return t? t==='dark' : matchMedia('(prefers-color-scheme: dark)').matches}
  function label(){if(btn){btn.setAttribute('aria-label', dark()?'Switch to light theme':'Switch to dark theme');
    btn.setAttribute('aria-pressed', dark()?'true':'false')}}
  label();
  if(btn)btn.addEventListener('click',function(){var t=dark()?'light':'dark'; root.dataset.theme=t;
    try{localStorage.setItem('dl-theme',t)}catch(e){} label()});
  document.querySelectorAll('table.sortable').forEach(function(tb){
    var ths=tb.querySelectorAll('th[data-sort]');
    ths.forEach(function(th){
      var b=th.querySelector('button'); if(!b)return;
      b.addEventListener('click',function(){
        var idx=Array.prototype.indexOf.call(th.parentNode.children,th);
        var dir=th.getAttribute('aria-sort')==='descending'?'ascending':'descending';
        ths.forEach(function(o){o.removeAttribute('aria-sort')}); th.setAttribute('aria-sort',dir);
        var body=tb.tBodies[0], rows=Array.prototype.slice.call(body.rows);
        rows.sort(function(x,y){
          var a=x.cells[idx].dataset.v, c=y.cells[idx].dataset.v;
          var na=a===''||a===undefined, nc=c===''||c===undefined;
          if(na||nc)return na-nc;
          var d=parseFloat(a)-parseFloat(c); if(isNaN(d))d=a.localeCompare(c);
          return dir==='ascending'?d:-d});
        rows.forEach(function(r){body.appendChild(r)});
      });
    });
  });
})();
</script>"""

_SUN = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        'stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="4.2"/>'
        '<path d="M12 2.5v2.2M12 19.3v2.2M2.5 12h2.2M19.3 12h2.2M5.3 5.3l1.6 1.6M17.1 17.1l1.6 1.6'
        'M5.3 18.7l1.6-1.6M17.1 6.9l1.6-1.6"/></svg>')

_MARK = ('<svg class="brand__mark" viewBox="0 0 32 32" aria-hidden="true">'
         '<circle cx="16" cy="16" r="13" fill="var(--print)" stroke="var(--green)" stroke-width="3.2"/>'
         '<path d="M16 3v26" stroke="var(--green)" stroke-width="1.6"/>'
         '<circle cx="16" cy="16" r="4.4" fill="var(--red)"/></svg>')


def esc(v) -> str:
    return html.escape(str(v), quote=True)


def head(title: str, desc: str, *, page_url: str = "", image: str = "assets/share-card.jpg",
         preload: str | None = None) -> str:
    """The document head. `title` is the page's own name; the site name is appended."""
    full = title if title == SITE_NAME else f"{title} | {SITE_NAME}"
    url = SITE_URL + page_url
    pre = (f'<link rel="preload" as="image" href="{esc(preload)}" fetchpriority="high">'
           if preload else "")
    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(full)}</title>
<meta name="description" content="{esc(desc)}">
<meta name="theme-color" content="#F3ECE0" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#131A24" media="(prefers-color-scheme: dark)">
<link rel="icon" href="{FAVICON}">
<link rel="canonical" href="{esc(url)}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="{SITE_NAME}">
<meta property="og:title" content="{esc(full)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:url" content="{esc(url)}">
<meta property="og:image" content="{SITE_URL}{image}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">
{THEME_BOOT}
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="{FONTS}">
{pre}
<style>{CSS}</style>
</head><body>
<a class="skip" href="#main">Skip to content</a>
"""


def nav(active: str) -> str:
    links = "".join(
        f'<a href="{href}"' + (' aria-current="page"' if key == active else "") + f">{esc(label)}</a>"
        for href, label, key in NAV
    )
    return (
        '<header class="nav"><div class="wrap nav__in">'
        f'<a class="brand" href="index.html">{_MARK}<span>{SITE_NAME}</span></a>'
        f'<nav class="nav__links" aria-label="Site">{links}</nav>'
        f'<button class="theme-btn" type="button" aria-label="Switch theme">{_SUN}</button>'
        '</div></header><main id="main" class="wrap">'
    )


def footer(updated: str) -> str:
    links = "".join(f'<a href="{href}">{esc(label)}</a>' for href, label, _ in NAV)
    return f"""</main>
<footer class="wrap foot"><div class="foot__in">
<div>
<p>Paper money only. No order-placement path exists in this system: it was deleted,
not disabled, and Kalshi prices are read-only. Fair value is the de-vigged sharp
bookmaker consensus; the model prices only where no sharp line exists.</p>
<p style="margin-top:10px">Data through {esc(updated)}. Source on
<a href="{REPO_URL}">GitHub</a>.</p>
</div>
<nav aria-label="Footer">{links}</nav>
</div></footer>
{SCRIPT}
</body></html>"""


def pagehead(title: str, blurb: str, image: str, alt: str = "") -> str:
    """A print-panel header: text on the left, the section's riso banner on the right."""
    return (
        '<div class="print pagehead">'
        f'<div class="pagehead__text"><h1>{esc(title)}</h1><p>{blurb}</p></div>'
        '<div class="pagehead__art">'
        f'<img src="assets/{image}.webp" srcset="assets/{image}-720.webp 720w, '
        f'assets/{image}.webp 1280w" sizes="(max-width:820px) 100vw, 780px" '
        f'width="1280" height="584" alt="{esc(alt)}" fetchpriority="high"></div>'
        '</div>'
    )
