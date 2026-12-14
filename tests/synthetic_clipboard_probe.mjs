// Public-only synthetic browser clipboard probe. No private source, account, profile or provider.
import fs from 'node:fs/promises';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { chromium, firefox } from 'playwright';
const engine = process.argv[2] || 'chromium';
if (!['chromium', 'firefox'].includes(engine)) throw new Error('Unsupported engine');
const out = path.resolve('artifacts', engine);
await fs.mkdir(out, { recursive: true });
const html = "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>Public synthetic clipboard probe</title>\n<style>body{font:16px system-ui,sans-serif;color:#172234;margin:0;background:#f7fafc}main{max-width:760px;padding:24px;margin:20px auto}section{padding:22px;background:white;border:1px solid #bfd0dc;border-radius:12px}button{padding:12px 18px;border:0;background:#075985;color:white;border-radius:8px;cursor:pointer}button:focus-visible{outline:4px solid #b45309;outline-offset:3px}#deny{background:#64748b;margin-left:12px}code{display:block;white-space:pre-wrap;overflow-wrap:anywhere;padding:14px;background:#f1f5f9}[role=\"status\"]{min-height:1.5em;margin-top:16px}textarea{display:block;box-sizing:border-box;width:100%;margin-top:14px}</style>\n</head><body><main><h1>Isolated clipboard semantics</h1><section><p>Owned synthetic multilingual sample</p><code id=\"payload\"></code>\n<button id=\"copy\" type=\"button\"></button><button id=\"deny\" type=\"button\">Synthetic rejection toggle</button>\n<p id=\"status\" role=\"status\" aria-live=\"polite\"></p><label for=\"paste\">Native paste verification target</label><textarea id=\"paste\" rows=\"2\"></textarea></section></main>\n<script>\nconst table={en:{copy:'Copy synthetic sample',ready:'Ready',success:'Copied synthetic sample',failure:'Copy unavailable'},\n de:{copy:'Synthetische Probe kopieren',ready:'Bereit',success:'Synthetische Probe kopiert',failure:'Kopieren nicht verfügbar'},\n th:{copy:'คัดลอกข้อมูลจำลอง',ready:'พร้อม',success:'คัดลอกข้อมูลจำลองแล้ว',failure:'ไม่สามารถคัดลอกได้'}};\nconst value='SYNTHETIC ONLY: Grüße · ภาษาไทย · e\\u0301 · 🔒';\nconst loc=new URL(location.href).searchParams.get('locale')||'en';\nconst t=table[loc]||table.en;document.documentElement.lang=loc;\nconst copy=document.querySelector('#copy');copy.textContent=t.copy;copy.setAttribute('aria-label',t.copy);\ndocument.querySelector('#payload').textContent=value;const status=document.querySelector('#status');status.textContent=t.ready;\nlet rejectNext=false;document.querySelector('#deny').addEventListener('click',()=>{rejectNext=true;});\ncopy.addEventListener('click',async()=>{copy.disabled=true;status.textContent='Pending';\n try{if(rejectNext){rejectNext=false;throw new DOMException('Synthetic rejection','NotAllowedError');}\n  if(!navigator.clipboard?.writeText)throw new DOMException('Unavailable','NotSupportedError');\n  await navigator.clipboard.writeText(value);status.textContent=t.success;\n }catch(error){status.textContent=t.failure;status.dataset.failure=error.name||'Unknown';}\n finally{copy.disabled=false;}\n});\n</script></body></html>";
const table = {
 en: { copy:'Copy synthetic sample',success:'Copied synthetic sample',failure:'Copy unavailable' },
 de: { copy:'Synthetische Probe kopieren',success:'Synthetische Probe kopiert',failure:'Kopieren nicht verfügbar' },
 th: { copy:'คัดลอกข้อมูลจำลอง',success:'คัดลอกข้อมูลจำลองแล้ว',failure:'ไม่สามารถคัดลอกได้' }
};
const expected = 'SYNTHETIC ONLY: Grüße · ภาษาไทย · e\u0301 · 🔒';
const server = http.createServer((req, res) => {
 res.writeHead(200, { 'content-type':'text/html; charset=utf-8','cache-control':'no-store' });res.end(html);
});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const url='http://127.0.0.1:'+server.address().port;
const rows=[],errors=[];let browser;
try {
 browser=await (engine==='chromium'?chromium:firefox).launch({headless:true});
 const ctx=await browser.newContext({viewport:{width:1200,height:900}});
 if(engine==='chromium') await ctx.grantPermissions(['clipboard-read','clipboard-write'], {origin:url});
 const page=await ctx.newPage();
 for(const locale of Object.keys(table)) for(const width of [1200,390]) {
  const t=table[locale];
  await page.setViewportSize({width,height:900});
  await page.goto(url+'/?locale='+locale,{waitUntil:'load'});
  const named=page.getByRole('button',{name:t.copy,exact:true});
  const count=await named.count();
  await page.keyboard.press('Tab');
  const focused=await page.evaluate(()=>document.activeElement?.id==='copy');
  const outline=await page.evaluate(()=>getComputedStyle(document.querySelector('#copy')).outlineStyle);
  if(count!==1||!focused||outline==='none')errors.push(engine+'/'+locale+'/'+width+': keyboard focus or name');
  await page.keyboard.press('Enter');
  await page.waitForFunction(()=>document.querySelector('#status')?.textContent!=='Pending',{timeout:5000});
  const positive=await page.locator('#status').innerText();
  const nativeWriteReported=positive===t.success;
  let readback='NOT_VERIFIED',readbackMethod='none';
  if(nativeWriteReported){
   try{
    const value=await page.evaluate(()=>navigator.clipboard.readText());
    readback=value===expected?'MATCH':'MISMATCH';readbackMethod='clipboard.readText';
   }catch{
    await page.locator('#paste').focus();
    await page.keyboard.press('Control+V');
    const value=await page.locator('#paste').inputValue();
    if(value){readback=value===expected?'MATCH':'MISMATCH';readbackMethod='native keyboard paste';}
   }
  }
  await page.screenshot({path:path.join(out,locale+'-'+width+'-positive.png'),fullPage:true});
  if(!nativeWriteReported||readback==='MISMATCH'||(engine==='chromium'&&readback!=='MATCH'))
   errors.push(engine+'/'+locale+'/'+width+': positive copy '+positive+'/'+readback);
  await page.goto(url+'/?locale='+locale,{waitUntil:'load'});
  await page.locator('#deny').click();
  await page.getByRole('button',{name:t.copy,exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('#status')?.textContent!=='Pending',{timeout:5000});
  const denied=await page.locator('#status').innerText();
  const failureType=await page.locator('#status').getAttribute('data-failure');
  if(denied!==t.failure||failureType!=='NotAllowedError')errors.push(engine+'/'+locale+'/'+width+': rejected copy not announced');
  await page.screenshot({path:path.join(out,locale+'-'+width+'-rejected.png'),fullPage:true});
  rows.push({engine,browser_version:browser.version(),locale,width,unique_name:count===1,keyboard_focus:focused,outline,
   native_write_reported:nativeWriteReported,clipboard_readback:readback,readback_method:readbackMethod,
   positive_status:positive,negative_status:denied,injected_failure:failureType});
 }
 await ctx.close();
}catch(e){errors.push('Infrastructure '+String(e?.stack||e));}
finally{if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));}
const report={grade:'REAL_BROWSER_TEST_SYNTHETIC_ONLY',engine,
 limitation:'Not private renderer #207, not actual assistive technology or authenticated provider HIL',
 runtime:{node:process.version,platform:process.platform,arch:process.arch,cpus:os.cpus().length,memory_bytes:os.totalmem(),sha:process.env.GITHUB_SHA||null},
 rows,errors,counts:{cases:rows.length,verified_native_effect:rows.filter(r=>r.clipboard_readback==='MATCH').length,
 native_effect_unknown:rows.filter(r=>r.clipboard_readback==='NOT_VERIFIED').length,
 injected_denials:rows.filter(r=>r.injected_failure==='NotAllowedError').length}};
await fs.writeFile(path.join(out,'report.json'),JSON.stringify(report,null,2)+'\n');
await fs.writeFile(path.join(out,'fixture.html'),html);
console.log(JSON.stringify({engine,counts:report.counts,errors},null,2));
if(errors.length)process.exitCode=1;
