// Public QA-only exact-source browser clipboard discriminator: no install, bootstrap, authentication, or private repo.
import fs from 'node:fs/promises';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import crypto from 'node:crypto';
import {chromium,firefox} from 'playwright';
const engine=process.argv[2]||'chromium';
if(!['chromium','firefox'].includes(engine))throw Error('Unsupported engine');
const out=path.resolve('artifacts',engine);await fs.mkdir(out,{recursive:true});
const donor=path.resolve('../donor/index.html');
const html=await fs.readFile(donor,'utf8');
const sourceHash=crypto.createHash('sha256').update(html).digest('hex');
const EXPECTED='e393008bdbdea0a3b78adb27cdb5654e01c974124758169351db20b6a7e95a90';
if(sourceHash!==EXPECTED)throw Error('Exact public donor identity mismatch '+sourceHash);
const server=http.createServer((req,res)=>{
 if(req.url?.startsWith('/index.html')){res.writeHead(200,{'content-type':'text/html;charset=utf-8','cache-control':'no-store'});res.end(html);}
 else{res.writeHead(404);res.end();}
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const url='http://127.0.0.1:'+server.address().port+'/index.html';
let browser;const rows=[],errors=[];
try{
 browser=await(engine==='chromium'?chromium:firefox).launch({headless:true});
 const ctx=await browser.newContext({viewport:{width:1200,height:900}});
 if(engine==='chromium')await ctx.grantPermissions(['clipboard-read','clipboard-write'],{origin:new URL(url).origin});
 const page=await ctx.newPage();
 await page.route('**/*',route=>route.request().url().startsWith(new URL(url).origin+'/')?route.continue():route.abort());
 for(const width of [1200,390]){
  await page.setViewportSize({width,height:900});
  await page.goto(url,{waitUntil:'domcontentloaded'});
  const selector='button[onclick^="copyScript("]';
  const copies=page.locator(selector);
  const count=await copies.count();
  if(count!==6)errors.push(engine+'/'+width+': expected six scoped Copy buttons, got '+count);
  const identities=[];
  for(let i=0;i<Math.min(count,6);i++){
   const button=copies.nth(i);
   const handler=await button.getAttribute('onclick');
   const m=handler?.match(/^copyScript\('([^']+)'\)$/);
   if(!m){errors.push(engine+'/'+width+'/'+i+': unexpected handler');continue;}
   const name=m[1];
   const expected=await page.evaluate(n=>USERSCRIPTS[n],name);
   if(typeof expected!=='string'||expected.length===0){errors.push(engine+'/'+width+'/'+name+': missing payload');continue;}
   await button.click();
   let matched=false;
   try{await page.waitForFunction(async value=>await navigator.clipboard.readText()===value,expected,{timeout:4500});matched=true;}
   catch(e){errors.push(engine+'/'+width+'/'+name+': native clipboard mismatch/timeout');}
   identities.push({script:name,bytes:Buffer.byteLength(expected),sha256:crypto.createHash('sha256').update(expected).digest('hex'),native_readback_match:matched});
  }
  const command=page.getByRole('button',{name:'Copy Windows setup command',exact:true});
  if(await command.count()!==1)errors.push(engine+'/'+width+': command role/name mismatch');
  const rawCommand=await command.getAttribute('onclick');
  const cmdMatch=rawCommand?.match(/^copyText\('([^']+)'\)$/);
  if(!cmdMatch)errors.push(engine+'/'+width+': command handler mismatch');
  else{
   await command.click();
   try{await page.waitForFunction(async value=>await navigator.clipboard.readText()===value,cmdMatch[1],{timeout:4500});}
   catch{errors.push(engine+'/'+width+': native command copy mismatch');}
  }
  await page.screenshot({path:path.join(out,width+'-native-copied.png'),fullPage:true});
  // Repeat with deliberate synthetic API rejection *and* deliberate native fallback refusal.
  // This is a behavioral counterexample, NOT a genuine permission denial.
  const SEED='SYNTHETIC-CLIPBOARD-SEED-NO-PRIVATE-DATA';
  await page.evaluate(async seed=>{
   await navigator.clipboard.writeText(seed);
   window.__nativeClipboardRead=navigator.clipboard.readText.bind(navigator.clipboard);
   Object.defineProperty(navigator.clipboard,'writeText',{configurable:true,value:()=>Promise.reject(new DOMException('Synthetic denial','NotAllowedError'))});
   window.__failedFallbackCalls=0;
   document.execCommand=(command)=>{if(command==='copy')window.__failedFallbackCalls++;return false;};
  },SEED);
  await copies.first().click();
  let falseSuccess=false,clipboardPreserved=false,fallbackCalls=0,toast='';
  try{
   await page.waitForFunction(()=>window.__failedFallbackCalls>0,{timeout:4500});
   fallbackCalls=await page.evaluate(()=>window.__failedFallbackCalls);
   toast=await page.locator('#bp-hub-toast').innerText();
   falseSuccess=toast.includes('Copied');
   const actual=await page.evaluate(()=>window.__nativeClipboardRead());
   clipboardPreserved=actual===SEED;
  }catch(e){errors.push(engine+'/'+width+': injected fallback did not complete: '+String(e));}
  await page.screenshot({path:path.join(out,width+'-false-success-reproduced.png'),fullPage:true});
  if(!falseSuccess||!clipboardPreserved||fallbackCalls<1)errors.push(engine+'/'+width+': first-failure counterexample not reproduced');
  rows.push({engine,browser_version:browser.version(),width,source_sha256:sourceHash,copy_controls:count,
   tested_script_copy:identities,command_copied:!!cmdMatch,
   rejected_write_and_execcommand_false:{injected:true,not_real_permission_denial:true,fallback_calls:fallbackCalls,clipboard_seed_preserved:clipboardPreserved,misleading_copied_toast:falseSuccess,toast}});
 }
 await ctx.close();
}catch(e){errors.push('Infrastructure '+String(e?.stack||e));}
finally{if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));}
const report={grade:'REAL_BROWSER_TEST_PUBLIC_DONOR_ONLY',donor_commit:'6072b9bcaa3d24797cf23b28bb2b3577bb74faed',donor_blob:'84172443f5d00d7a0fb34111ad64f5ecd4fefecb',
 source_sha256:sourceHash,engine,runtime:{node:process.version,platform:process.platform,cpus:os.cpus().length,memory_bytes:os.totalmem(),sha:process.env.GITHUB_SHA||null},
 rows,errors,counts:{viewports:rows.length,native_script_copies:rows.reduce((n,r)=>n+r.tested_script_copy.filter(x=>x.native_readback_match).length,0),
 false_success_counterexamples:rows.filter(r=>r.rejected_write_and_execcommand_false.misleading_copied_toast&&r.rejected_write_and_execcommand_false.clipboard_seed_preserved).length}};
await fs.writeFile(path.join(out,'report.json'),JSON.stringify(report,null,2)+'\n');
console.log(JSON.stringify({engine,counts:report.counts,errors},null,2));
if(errors.length)process.exitCode=1;