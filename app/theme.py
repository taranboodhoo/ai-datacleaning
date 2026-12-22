"""Portal styles, matching the WealthAI platform UI (JarvisUI: shadcn/ui "new-york", warm-slate theme).

Plain CSS, no build step. Every colour comes from the tokens in :root; nothing below uses a raw colour.
Class names and ids are part of the page contract (tests and inline JS use them): restyle, don't rename.
"""

FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
         '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>')

CSS = """
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap');

/* ---------------------------------------------------------------- tokens */
:root{
  --background:hsl(40 30% 97%); --foreground:hsl(220 45% 12%);
  --card:#fff; --card-foreground:hsl(220 45% 12%);
  --primary:hsl(220 55% 18%); --primary-foreground:hsl(40 30% 97%);
  --secondary:hsl(40 20% 92%); --secondary-foreground:hsl(220 45% 18%);
  --accent:hsl(215 85% 55%); --accent-soft:hsl(215 90% 96%);
  /* link text: --accent is 3.8:1 on the background, below 4.5:1; this is 5.9:1 */
  --accent-text:hsl(215 85% 42%);
  --muted:hsl(40 15% 93%); --muted-foreground:hsl(220 20% 28%);
  --border:hsl(220 15% 88%); --input:hsl(220 15% 88%); --ring:hsl(215 85% 55%);
  --success:hsl(145 55% 38%); --warning:hsl(38 92% 50%); --destructive:hsl(0 72% 51%);
  --success-soft:hsl(145 55% 38% / .12); --warning-soft:hsl(38 92% 50% / .15);
  --destructive-soft:hsl(0 72% 51% / .10); --purple-soft:hsl(260 60% 55% / .10);
  --success-text:hsl(145 55% 24%); --warning-text:hsl(30 90% 28%); --destructive-text:hsl(0 72% 40%);
  --radius:.75rem;
  --shadow-sm:0 1px 2px 0 hsl(220 45% 12% / .04);
  --shadow-md:0 4px 16px -4px hsl(220 45% 12% / .08);
  --sidebar-bg:hsl(40 47% 96%); --sidebar-fg:hsl(220 19% 28%);
  --sidebar-border:hsl(46 24% 83%);
  --sidebar-active-bg:hsl(211 100% 95%); --sidebar-active-fg:hsl(212 100% 41%);
  --font-sans:"Inter",system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;
  --font-mono:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,monospace;
  --focus-ring:0 0 0 3px color-mix(in srgb,var(--ring) 50%,transparent);
}

/* ---------------------------------------------------------------- base */
*{box-sizing:border-box}
html,body{margin:0;min-height:100%}
body{font:14px/1.5 var(--font-sans);color:var(--foreground);background:var(--background);
  -webkit-font-smoothing:antialiased;-moz-osx-font-smoothing:grayscale}
a{color:var(--accent-text);text-decoration:none}a:hover{text-decoration:underline}
h1{font-size:24px;font-weight:600;letter-spacing:-.02em;line-height:1.25;margin:0}
h2{font-size:16px;font-weight:600;letter-spacing:-.01em;margin:32px 0 12px}
h3{font-size:14px;font-weight:600}
.muted{color:var(--muted-foreground)}
.mono,code{font-family:var(--font-mono);font-size:12.5px}
:focus-visible{outline:none;box-shadow:var(--focus-ring)}

/* ---------------------------------------------------------------- shell */
.shell{display:flex;min-height:100vh}
.sidebar{width:256px;flex:0 0 256px;height:100vh;position:sticky;top:0;display:flex;flex-direction:column;gap:4px;
  background:var(--sidebar-bg);border-right:1px solid var(--sidebar-border);padding:20px 12px}
.sidebar .brand{display:flex;align-items:center;height:38px;padding:0 12px;margin-bottom:20px;color:var(--foreground)}
.sidebar .brand img{height:38px;width:auto}
.sidebar .brand .wordmark{font-size:19px;font-weight:700;letter-spacing:-.03em}
.sidebar .section{font-size:11px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;
  color:var(--sidebar-fg);padding:8px 12px 4px}
.sidebar nav{display:flex;flex-direction:column;gap:2px}
.sidebar nav a{display:flex;align-items:center;gap:10px;padding:8px 12px;border-radius:8px;color:var(--sidebar-fg);
  font-weight:400;text-decoration:none}
.sidebar nav a svg{width:16px;height:16px;flex:0 0 16px;stroke:currentColor}
.sidebar nav a:hover{background:var(--muted)}
.sidebar nav a.active{background:var(--sidebar-active-bg);color:var(--sidebar-active-fg);font-weight:500}
.sidebar .foot{margin-top:auto;padding:8px 12px;font-size:12px;color:var(--sidebar-fg)}
.content{flex:1;min-width:0}
main{max-width:1200px;margin:0 auto;padding:28px 32px 48px}

/* page header: title, subtitle, actions on the right */
.page-head{display:flex;align-items:flex-start;justify-content:space-between;gap:16px;flex-wrap:wrap;margin-bottom:24px}
.page-head .title{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.page-head .subtitle{margin:4px 0 0;color:var(--muted-foreground)}
.page-head .actions{display:flex;gap:8px;flex-wrap:wrap;align-items:center;justify-content:flex-end;margin-left:auto}
.page-head .actions form{margin:0}

@media (max-width:767px){
  .shell{flex-direction:column}
  .sidebar{width:100%;flex:none;height:auto;position:sticky;top:0;z-index:10;flex-direction:row;align-items:center;
    gap:8px;padding:10px 16px;border-right:0;border-bottom:1px solid var(--sidebar-border);overflow-x:auto}
  .sidebar .brand{margin:0 8px 0 0;padding:0;height:32px}.sidebar .brand img{height:30px}
  .sidebar .section,.sidebar .foot{display:none}
  .sidebar nav{flex-direction:row}
  .sidebar nav a{white-space:nowrap}
  main{padding:20px 16px 40px}
}

/* ---------------------------------------------------------------- surfaces */
.card{background:var(--card);color:var(--card-foreground);border:1px solid var(--border);border-radius:var(--radius);
  box-shadow:var(--shadow-sm);padding:20px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(118px,1fr));gap:12px;margin-top:16px}
.stat{background:var(--card);border:1px solid var(--border);border-radius:var(--radius);box-shadow:var(--shadow-sm);
  padding:14px 16px}
.stat div{color:var(--muted-foreground);font-size:13px;font-weight:500}
.stat b{display:block;margin-top:2px;font-size:24px;font-weight:600;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.stat.s-green{background:var(--success-soft);border-color:color-mix(in srgb,var(--success) 30%,transparent)}
.stat.s-green b,.stat.s-green div{color:var(--success-text)}
.stat.s-amber{background:var(--warning-soft);border-color:color-mix(in srgb,var(--warning) 35%,transparent)}
.stat.s-amber b,.stat.s-amber div{color:var(--warning-text)}
.stat.s-red{background:var(--destructive-soft);border-color:color-mix(in srgb,var(--destructive) 30%,transparent)}
.stat.s-red b,.stat.s-red div{color:var(--destructive-text)}

/* ---------------------------------------------------------------- forms */
label{display:block;font-size:14px;font-weight:500;margin:16px 0 6px}
input[type=text],input[type=date],input[type=email],input[type=search],select{
  height:36px;width:100%;padding:0 12px;border:1px solid var(--input);border-radius:6px;background:var(--background);
  color:var(--foreground);font:inherit;box-shadow:var(--shadow-sm);transition:border-color .15s,box-shadow .15s}
input[type=text]:focus-visible,input[type=date]:focus-visible,select:focus-visible{border-color:var(--ring);box-shadow:var(--focus-ring)}
input[type=checkbox]{accent-color:var(--primary);width:14px;height:14px;vertical-align:-2px;margin:0 6px 0 0}
input[type=file]{font:inherit;color:var(--muted-foreground)}
input[type=file]::file-selector-button{height:32px;padding:0 12px;margin-right:10px;border:1px solid var(--border);
  border-radius:6px;background:var(--card);color:var(--foreground);font:inherit;font-weight:500;cursor:pointer}
input[type=file]::file-selector-button:hover{background:var(--muted)}
.drop{border:1.5px dashed var(--border);border-radius:var(--radius);background:var(--card);padding:28px;text-align:center;
  color:var(--muted-foreground);transition:border-color .15s,background .15s}
.drop:hover,.drop.dragover{border-color:var(--accent);background:var(--accent-soft)}

/* ---------------------------------------------------------------- buttons */
button,.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;height:36px;padding:0 16px;
  border:1px solid transparent;border-radius:6px;background:var(--primary);color:var(--primary-foreground);
  font:500 14px/1 var(--font-sans);white-space:nowrap;cursor:pointer;text-decoration:none;box-shadow:var(--shadow-sm);
  transition:opacity .15s,background .15s}
button:hover,.btn:hover{opacity:.9;text-decoration:none}
.btn.ghost,button.ghost{background:var(--background);color:var(--foreground);border-color:var(--border)}
.btn.ghost:hover,button.ghost:hover{background:var(--muted);opacity:1}
.btn.secondary,button.secondary{background:var(--secondary);color:var(--secondary-foreground)}
.small,.btn.small,button.small{height:32px;padding:0 12px;font-size:13px}
button:disabled,.btn[aria-disabled=true]{opacity:.5;pointer-events:none;cursor:default}
.filters{gap:6px}
.filters button{height:32px;padding:0 12px;font-size:13px;background:var(--background);color:var(--foreground);
  border-color:var(--border);box-shadow:none}
.filters button:hover{background:var(--muted);opacity:1}
.filters button.on{background:var(--primary);color:var(--primary-foreground);border-color:var(--primary)}

/* ---------------------------------------------------------------- tables */
.scroll{overflow:auto;max-height:520px;background:var(--card);border:1px solid var(--border);border-radius:var(--radius);
  box-shadow:var(--shadow-sm)}
table{border-collapse:separate;border-spacing:0;width:100%;font-size:13px;background:var(--card)}
th,td{border-bottom:1px solid var(--border);padding:8px 12px;text-align:left;vertical-align:top}
th{position:sticky;top:0;z-index:1;background:var(--secondary);color:var(--muted-foreground);font-weight:600;white-space:nowrap}
tr:last-child>td{border-bottom:0}
tr:hover>td{background-color:var(--muted)}
.preview td,.preview th{white-space:nowrap}
.preview td:first-child{font-family:var(--font-mono);font-size:12px;color:var(--muted-foreground)}

/* cell states: a translucent tint drawn over the cell, so row hover still shows underneath */
td.changed{background-image:linear-gradient(var(--success-soft),var(--success-soft))}
td.warning{background-image:linear-gradient(var(--warning-soft),var(--warning-soft))}
td.error{background-image:linear-gradient(var(--destructive-soft),var(--destructive-soft))}
td.edited{background-image:linear-gradient(var(--accent-soft),var(--accent-soft))}
th.extra{background-image:linear-gradient(var(--purple-soft),var(--purple-soft))}
td[contenteditable]{cursor:text}
td[contenteditable]:focus{outline:2px solid var(--ring);outline-offset:-2px;background:var(--card);background-image:none}
.preview tr.hl>td{background-color:var(--warning-soft)}
.preview td.hlcell{outline:2px solid var(--warning);outline-offset:-2px}

/* ---------------------------------------------------------------- badges */
.pill{display:inline-flex;align-items:center;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:600;line-height:18px;
  white-space:nowrap}
.green{background:var(--success-soft);color:var(--success-text)}
.amber{background:var(--warning-soft);color:var(--warning-text)}
.red{background:var(--destructive-soft);color:var(--destructive-text)}
.grey{background:var(--muted);color:var(--muted-foreground)}
.purple{background:var(--purple-soft);color:var(--foreground)}
p.pill{display:inline-flex;margin:0 0 12px;white-space:normal;line-height:1.5;padding:4px 12px}

/* ---------------------------------------------------------------- misc */
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.legend{display:flex;flex-wrap:wrap;gap:16px;font-size:13px;color:var(--muted-foreground)}
.legend span{display:inline-flex;gap:6px;align-items:center}
ul.files{list-style:none;margin:0 0 8px;padding:0;display:flex;flex-wrap:wrap;gap:6px}
ul.files li{font-family:var(--font-mono);font-size:12.5px;padding:3px 10px;border:1px solid var(--border);border-radius:6px;
  background:var(--card);color:var(--foreground)}
ul.files li.chosen{flex-basis:100%;font-family:var(--font-sans);font-size:13px;display:flex;gap:24px;flex-wrap:wrap;
  margin-top:6px;padding:10px 14px;border-radius:var(--radius);box-shadow:var(--shadow-sm);color:var(--muted-foreground)}
ul.files li.chosen b{color:var(--foreground);font-weight:500}
details>summary{cursor:pointer}
details.opt summary,.each summary{color:var(--accent-text);font-size:13px}
.fill{display:flex;gap:6px;margin-top:8px;flex-wrap:wrap}
.fill input,.fill select,.each input,.each select{height:32px;width:auto;min-width:160px;font-size:13px;padding:0 10px}
.fill button{height:32px;padding:0 12px;font-size:13px}
.each{margin-top:8px}.each table{margin-top:6px;width:auto}.each td,.each th{padding:4px 8px}
a.rowlink{cursor:pointer;color:var(--accent-text);font-family:var(--font-mono);font-size:12px;text-decoration:underline;
  text-underline-offset:2px}
.loading{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px;min-height:55vh;text-align:center}
.spinner{width:36px;height:36px;border:3px solid var(--border);border-top-color:var(--accent);border-radius:50%;
  animation:spin .8s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
@media (prefers-reduced-motion:reduce){.spinner{animation-duration:2.4s}}
#sumwrap ul{margin:6px 0;padding-left:20px}
details.collapse>summary{list-style:none;display:flex;align-items:center;gap:8px;cursor:pointer}
details.collapse>summary::-webkit-details-marker{display:none}
details.collapse>summary::after{content:"Collapse";margin-left:auto;font-size:13px;color:var(--accent-text)}
details.collapse:not([open])>summary::after{content:"Expand"}
details.collapse>summary h2{margin:16px 0 8px}
.dup{margin-bottom:12px;padding:14px 16px}
.dup .dhead{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:8px}
.dup .dhead form{margin:0}.dup .dhead .acts{margin-left:auto;display:flex;gap:6px}
.dup td.diff{background:var(--warning-soft)}
.soon{font-size:11px;font-weight:500;margin-left:6px;padding:1px 6px;border-radius:999px;background:var(--secondary);
  color:var(--secondary-foreground)}
#pvwrap:fullscreen{background:var(--background);padding:16px;overflow:auto}
#pvwrap:fullscreen #pvbox{max-height:calc(100vh - 90px)!important}
#pvwrap:-webkit-full-screen{background:var(--background);padding:16px;overflow:auto}
#pvwrap:-webkit-full-screen #pvbox{max-height:calc(100vh - 90px)!important}
"""
