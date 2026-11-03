// Repository screenshots: production UI, isolated English fixtures, no real accounts.
// Run npm run build first, then: node tests/screenshots-miniapp.cjs
const { chromium } = require('playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const comparison = process.argv.includes('--comparison');
const timestamp = Date.parse('2026-09-20T12:00:00Z') / 1000;
const jobs = [
  {id:'sample-01',source:'youtube_video',mode:'video',status:'downloading',pct:64,title:'A weekend by the ocean',url:'https://www.youtube.com/watch?v=sample',ts:timestamp},
  {id:'sample-02',source:'instagram',mode:'video',status:'done',pct:100,title:'Small moments, big memories',url:'https://www.instagram.com/p/sample/',ts:timestamp-1800},
  {id:'sample-03',source:'tiktok',mode:'video',status:'error',pct:null,title:'Behind the scenes',url:'https://www.tiktok.com/@sample/video/123',ts:timestamp-86400,failure:{message_key:'authentication'}},
];
const fields = [...fs.readFileSync(path.join(root,'frontend/settings-fields.ts'),'utf8').matchAll(/key:\s*"([^"]+)"[\s\S]*?min:\s*(\d+)/g)];
const settings = {lang:'en',whitelist:'0',notify_no_access:'0',cache:'1',engine_pref:'auto',titles_mode:'private',audio_too:'0',
  flags:{thumbnails:'1',verify_media:'1',verify_deep:'0',eng_cobalt:'1',eng_tikwm:'1',ytdlp_sleep:'0'},
  tunables:Object.fromEntries(fields.map(m=>[m[1],Number(m[2])])),cache_info:{entries:12,max:200},cookies_info:{present:true,days:42,updated:timestamp-86400}};
if (comparison) {
  settings.cache_info = {entries:26,max:1000};
  Object.assign(settings.tunables,{cache_max:1000,cache_clear_days:7,cookies_warn_days:3});
  settings.cookies_info.days=90;
  jobs[0].pct=65;
}
(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.env.PLAYWRIGHT_CHANNEL || 'msedge'});
  try {
    const context=await browser.newContext({viewport:{width:430,height:1000},deviceScaleFactor:2,locale:'en-US',timezoneId:'UTC',reducedMotion:'reduce'});
    await context.addInitScript(()=>{
      localStorage.setItem('sdp-lang','en'); localStorage.setItem('sdp-theme','light');
      window.Telegram={WebApp:{initData:'screenshot-fixture-only',colorScheme:'light',ready(){},expand(){},onEvent(){},offEvent(){}}};
    });
    await context.route('**/*',async route=>{
      const u=new URL(route.request().url());
      if(u.hostname!=='sdp.test') return route.fulfill({body:'',contentType:'text/plain'});
      if(u.pathname==='/') return route.fulfill({body:fs.readFileSync(path.join(root,'index.html')),contentType:'text/html'});
      if(u.pathname==='/assets/material.js') return route.fulfill({body:fs.readFileSync(path.join(root,'static/material.js')),contentType:'application/javascript'});
      const data={
        '/api/progress':{ok:true,admin:true,jobs:comparison?[]:[jobs[0]]},
        '/api/history':{ok:true,jobs:comparison?['Instagram','TikTok','Instagram','Instagram'].map((source,i)=>({...jobs[1],id:`example-${i}`,source:source.toLowerCase(),title:['A quiet afternoon','Behind the scenes','City moments','On the road'][i],ts:timestamp-i*3600})):jobs,next_before:null,next_before_id:null},
        '/api/preview':{ok:true,info:{title:'BLACK SPIKES - AUREA (Official Video) | Napalm Records',uploader:'Napalm Records',duration:316,size:197*1048576}},
        '/api/settings':{ok:true,settings},
        '/api/services':{ok:true,services:[{id:'youtube',label:'YouTube',enabled:true,tier:'extended'}]},
        '/api/access':{ok:true,access:[]},
        '/api/stats':{ok:true,stats:comparison?{total:148,ok:131,fail:17,by_source:[{name:'Instagram',c:93},{name:'TikTok',c:37},{name:'YouTube',c:8},{name:'YouTube Shorts',c:6},{name:'MP3 (audio)',c:3},{name:'TikTok carousel',c:1}],by_chat:[{name:'Example group',c:144},{name:'Private chat',c:4}]}:{total:128,ok:124,fail:4,by_source:[{source:'youtube_video',c:76},{source:'instagram',c:32},{source:'tiktok',c:20}],by_chat:[{name:'Personal chat',c:128}]}}
      }[u.pathname];
      return route.fulfill({status:data?200:404,json:data||{ok:false}});
    });
    const page=await context.newPage();
    const errors=[];page.on('pageerror',e=>errors.push(e.message));
    await page.goto('https://sdp.test/');
    await page.getByText('Administrator',{exact:true}).waitFor();
    const shot=async name=>{
      await page.evaluate(()=>document.fonts.ready);
      await page.screenshot({path:path.join(root,'docs',`miniapp-${name}-en.png`),animations:'disabled'});
    };
    assert.equal(await page.locator('.brand small').count(),0);
    assert.equal(await page.getByText('Link → your Telegram',{exact:true}).count(),0);
    if(comparison) {
      await page.setViewportSize({width:520,height:1200});
      await page.getByRole('button',{name:'Settings',exact:true}).click();
      await page.getByRole('combobox',{name:'Theme',exact:true}).selectOption('dark');
      const capture=async (name,locator)=>{
        await page.evaluate(()=>document.fonts.ready);
        // Keep the real layout, but frame each complete section with breathing room.
        // Visibility affects only the capture, never production styles or geometry.
        const padding=24;
        await locator.evaluate(el=>el.setAttribute('data-capture-section',''));
        try {
          const height=await locator.evaluate(el=>el.getBoundingClientRect().height);
          await page.setViewportSize({width:520,height:Math.max(1200,Math.ceil(height)+padding*2+160)});
          await locator.evaluate((el,pad)=>window.scrollTo(0,Math.max(0,el.getBoundingClientRect().top+window.scrollY-pad)),padding);
          const bounds=await locator.boundingBox();
          assert.ok(bounds && bounds.width>0 && bounds.height>0,'section has visible bounds');
          const top=Math.max(0,Math.floor(bounds.y-padding));
          const bottom=Math.ceil(bounds.y+bounds.height+padding);
          assert.ok(bottom<=page.viewportSize().height,'complete section fits viewport');
          await page.screenshot({
            path:path.join(root,'docs',`compare-${name}-new-en.png`),
            animations:'disabled',caret:'hide',
            clip:{x:0,y:top,width:520,height:bottom-top},
            style:'body * { visibility: hidden !important; } [data-capture-section], [data-capture-section] * { visibility: visible !important; }',
          });
        } finally {
          await locator.evaluate(el=>el.removeAttribute('data-capture-section'));
        }
      };
      await page.getByRole('button',{name:'Home',exact:true}).click();
      await page.locator('textarea').fill('https://www.youtube.com/watch?v=rm2GvfboBtg');
      await page.locator('.preview').waitFor();
      await page.locator('textarea').blur();
      await capture('07-preview',page.locator('.composer'));
      await page.getByRole('button',{name:'History',exact:true}).click();
      await page.getByText('A quiet afternoon',{exact:true}).waitFor();
      await capture('05-history',page.locator('section:not([hidden]) .job-list'));
      await page.getByRole('button',{name:'Settings',exact:true}).click();
      await capture('04-settings',page.locator('.preferences'));
      const group=name=>page.locator('details').filter({has:page.locator('summary').filter({hasText:name})});
      for(const [label,name] of [['Engines','04-engines'],['Cache downloads','04-cache'],['Cookies · present','06-cookies'],['Bot statistics','03-stats']]) {
        const section=group(label);
        await section.locator('summary').click();
        if(name==='03-stats') await section.getByText('148',{exact:true}).waitFor();
        await capture(name,section);
        await section.locator('summary').click();
      }
      // Return an active fixture through the normal API; do not edit the rendered UI.
      await context.route('**/api/progress',route=>route.fulfill({json:{ok:true,admin:true,jobs:[jobs[0]]}}));
      await page.getByRole('button',{name:'Home',exact:true}).click();
      await page.locator('.activity progress.linear-progress').waitFor();
      await capture('02-progress',page.locator('.activity'));
      assert.deepEqual(errors,[]);
      console.log('Saved 8 dark English comparison crops from the real UI.');
      return;
    }
    await shot('home-light');
    await page.getByRole('button',{name:'History',exact:true}).click();
    await page.getByText('Small moments, big memories',{exact:true}).waitFor();
    await shot('history-light');
    await page.getByRole('button',{name:'Behind the scenes'}).click();
    await shot('history-details');
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByText('Cookies · present',{exact:true}).waitFor();
    await shot('settings-light');
    await page.getByText('Cookies · present',{exact:true}).click();
    await page.getByText('Cookies · present',{exact:true}).evaluate(el=>window.scrollTo(0,el.getBoundingClientRect().top+window.scrollY-110));
    await shot('cookies-light');
    await page.getByRole('combobox',{name:'Theme',exact:true}).selectOption('dark');
    await page.getByRole('button',{name:'Home',exact:true}).click();
    await page.evaluate(()=>window.scrollTo(0,0));
    await shot('home-dark');
    await page.setViewportSize({width:1440,height:1050});
    await shot('desktop-dark');
    assert.deepEqual(errors,[]);
    console.log('Saved 7 English repository screenshots; removed-copy assertions passed.');
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
