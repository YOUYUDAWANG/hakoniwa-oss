// 在整页对话和实际沙箱里走一遍，消息和存储限于本地夹具。--live 只允许线上静态文件。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {launchChromium} from './_playwright_helper.mjs';

const live = process.argv.includes('--live');
const base = live ? 'https://hakoniwa.example.com' : 'https://talk.fixture.test';
const reader = fs.readFileSync('hakoniwa/static/space/sandbox-controls.js', 'utf8');
const objects = [
  {id: 7, slug: 'offbeat', version: 1, title: '听一听第二下', code_html:
    '<style>section{display:flex;align-items:center;gap:10px;flex-wrap:wrap}input{width:120px;accent-color:var(--hk-accent)}</style>' +
    '<section><button class="hk-primary" id="play">播放两拍</button><label>第二下推迟 <output id="ms">0</output> ms<br>' +
    '<input data-chat-state id="delayMs" type="range" min="0" max="200" step="50" value="0"></label></section>' +
    '<script>const range=document.querySelector("input");range.oninput=()=>ms.value=range.value;' +
    'play.onclick=async()=>{const c=new AudioContext();await c.resume();for(const t of [0,.25+range.value/1000,.5,.75+range.value/1000]){' +
    'const s=c.createOscillator(),g=c.createGain();s.connect(g).connect(c.destination);g.gain.value=.025;' +
    's.start(c.currentTime+t);s.stop(c.currentTime+t+.04)}play.textContent="播放中";setTimeout(()=>{c.close();play.textContent="再听一次"},1000)}</script>'},
  {id: 8, slug: 'plan', version: 3, title: '两条路线', code_html:
    '<label><input type="checkbox" data-chat-state id="express"> 走快线</label><p id="eta">50 分钟</p>' +
    '<script>express.onchange=()=>eta.textContent=express.checked?"32 分钟":"50 分钟"</script>'},
];
const assistant = {id: 2, role:'assistant', parent_id:1, status:'done', created_at:new Date().toISOString(), parts:[
  {type:'text', text:'注意每拍里的**第二下**。往后拖一点，听起来就松了。\n\n[听一听第二下](hakoniwa://creation/offbeat)\n\n调回零，两下就又均匀了。'},
  {type:'page',slug:'offbeat'}, {type:'page',slug:'offbeat'},
]};
const first = {id:1,role:'user',status:'done',parts:[{type:'text',text:'为什么有的鼓点听起来会摇摆？'}]};
const browser = await launchChromium();
try {
  for (const width of [390, 1280]) {
    const context = await browser.newContext({viewport:{width,height:844}});
    const page = await context.newPage();
    page.setDefaultTimeout(9000);
    const errors = [], sent = [], db = new Map();
    let history = [first, assistant], previous, holdManualSave, ready, releaseLayout = false;
    const [drum] = objects;
    const originalHtml=drum.code_html;
    Object.assign(drum,{version:1,user_heart:0,shelf_area:null});
    page.on('pageerror', e => errors.push(e.message));
    await context.route('**/*', async route => {
      const req = route.request(), u = new URL(req.url()), p = u.pathname;
      if (u.origin !== base) return route.abort();
      if (p === '/fixture') return route.fulfill({contentType:'text/html; charset=utf-8',body:
        '<meta name="viewport" content="width=device-width,initial-scale=1"><style>body{margin:0}</style><div id="host" style="height:100dvh"></div>' +
        '<script type="module">import space from "/static/space/space-shell.js"; await space(document.querySelector("#host"));</script>'});
      if (p.startsWith('/static/') && req.method() === 'GET') {
        if (live) return route.continue();
        const f = path.join('hakoniwa', p);
        if (!fs.existsSync(f)) return route.abort();
        return route.fulfill({path:f});
      }
      if (!p.startsWith('/api/')) return route.abort();
      const json = data => route.fulfill({json:data});
      const thread = {id:42,title:'虹夏',pin:'main'};
      if (p === '/api/chat/threads') return json({threads:[thread]});
      if (p === '/api/chat/threads/42') {
        if (ready && releaseLayout) {
          history = [...history.slice(0,-1), ready];
          ready = null;
        }
        return json({thread,messages:history,presentation_pending:Boolean(ready)});
      }
      if (p === '/api/chat/threads/42/messages') {
        const body = req.postDataJSON();
        sent.push(body);
        const user = {...first,id:3,parent_id:2,parts:[{type:'text',text:body.text}]};
        const message = {...assistant,id:4,parent_id:3,parts:[
          {type:'text',text:'快线少花 18 分钟。\n\n[两条路线](hakoniwa://creation/plan)\n\n勾选后看时间怎么变。\n\n[没做过](hakoniwa://creation/fake)\n\n~~~md\n[例子](hakoniwa://creation/offbeat)\n~~~'},
          {type:'page',slug:'plan'},
        ]};
        // 正文已完成，下一次静默同步才取到小夏生成的交互。
        const initial = {...message,parts:[{type:'text',text:'快线少花 18 分钟。'}]};
        history = [first,assistant,user,initial];
        ready = message;
        const event = (name,data) => 'event: '+name+'\ndata: '+JSON.stringify(data)+'\n\n';
        return route.fulfill({contentType:'text/event-stream', body:
          event('start',{thread,user,assistant:{...initial,status:'streaming',parts:[]}}) +
          event('done',{message:initial,presentation_pending:true})});
      }
      if (p === '/api/sanctuary/creations') return json(objects.filter(o=>!u.searchParams.has('saved') || o.user_heart)
        .map(({code_html,...rest}) => rest));
      if (p.startsWith('/api/sanctuary/creations/')) {
        const key = p.split('/')[4], obj = objects.find(o=>o.slug===key || String(o.id)===key);
        if (!obj) return route.fulfill({status:404,json:{}});
        if (u.searchParams.get('preview')==='previous') return json(previous);
        if (p.endsWith('/heart')) {
          const data=req.postDataJSON();
          obj.user_heart=data.heart;
          obj.shelf_area=data.heart?(data.shelf_area||null):null;
          return json(obj);
        }
        if (p.endsWith('/kv')) return json({data:{chat_controls:db.get(obj.slug)}});
        if (p.endsWith('/kv/chat_controls')) {
          if (req.method() === 'PUT') {
            const value = req.postDataJSON().value;
            if (holdManualSave && JSON.parse(value).controls?.delayMs === 150) await holdManualSave;
            db.set(obj.slug,value);
          }
          return json({ok:true,value:db.get(obj.slug) ?? null});
        }
        const {id,slug,version} = obj;
        return json({...obj,kind:'mini_tool',placement:'library',reader_script:
          "<script data-object='"+JSON.stringify({id,slug,version})+"'>"+reader+'</script>'});
      }
      return json({});
    });
    await page.goto(base+'/fixture#/space/talk?thread=42');
    const reply = page.locator('.ask-answer[data-msg-id="2"] .ask-md');
    const groove = reply.frameLocator('iframe');
    const slider = groove.locator('#delayMs');
    await slider.waitFor();
    assert.deepEqual(await reply.evaluate(el=>[...el.children].map(n=>n.tagName)),['P','DIV','P']);
    assert.equal(await page.locator('.ask-work').count(),1);
    assert.equal(await reply.locator('iframe').getAttribute('sandbox'),'allow-scripts');
    const save = page.waitForRequest(r=>r.method()==='PUT' && r.url().endsWith('/kv/chat_controls'));
    await slider.press('End');
    await slider.press('ArrowLeft');
    await save;
    assert.equal(await groove.locator('#ms').textContent(),'150');
    await groove.getByText('播放两拍').click();
    await groove.getByText('再听一次').waitFor();
    assert.ok(await reply.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    if (process.env.SHOT_DIR) await page.screenshot({path:path.join(process.env.SHOT_DIR,'reply-'+width+'.png')});
    await page.locator('.ask-input').fill('【验收】按我刚调的再来一次');
    await page.locator('.ask-send').click();
    await page.locator('.ask-answer[data-msg-id="4"]').getByText('快线少花 18 分钟。').waitFor();
    assert.equal(await page.locator('.ask-answer[data-msg-id="4"] iframe').count(),0);
    await page.locator('.ask-input').fill('还想问点别的');
    releaseLayout = true;
    const plan = page.locator('.ask-answer[data-msg-id="4"] .ask-md').frameLocator('iframe');
    await plan.locator('#express').waitFor();
    assert.equal(await page.locator('.ask-input').inputValue(),'还想问点别的');
    assert.equal(await page.locator('.ask-answer[data-msg-id="4"]').count(),1);
    await page.locator('.ask-answer[data-msg-id="4"] .ask-work').scrollIntoViewIfNeeded();
    await plan.locator('#express').press('Space');
    assert.equal(await plan.locator('#eta').textContent(),'32 分钟');
    assert.equal(sent[0].scope.object,'slug:offbeat');
    assert.deepEqual(sent[0].kit_snapshot,{id:7,slug:'offbeat',version:1,state:{delayMs:150}});
    assert.equal(await page.locator('.ask-work').count(),2);
    assert.equal(await page.getByRole('button',{name:/没做过/}).count(),1);
    await reply.getByRole('button',{name:'收起'}).click();
    await reply.getByRole('button',{name:'展开互动'}).click();
    await groove.getByText('150',{exact:true}).waitFor();
    await page.reload();
    await groove.getByText('150',{exact:true}).waitFor();
    await plan.getByText('32 分钟').waitFor();
    await page.locator('.ask-input').fill('【验收】保留草稿，给它加一项');
    await reply.getByRole('button',{name:'边聊边改'}).click();
    const pane=page.getByRole('complementary',{name:'一起修改'});
    const liveWork=pane.frameLocator('iframe');
    await liveWork.getByText('150',{exact:true}).waitFor();
    assert.equal(await page.locator('.ask-input').inputValue(),'【验收】保留草稿，给它加一项');
    assert.equal(await reply.locator('iframe').count(),0);
    const a=await pane.boundingBox(), b=await page.locator('.ask-main').boundingBox();
    assert.ok(width>760 ? a.x>=b.x+b.width-1 : a.y+a.height<=b.y+1);
    if(width<=760){
      await pane.getByLabel('放大作品').click();
      assert.ok((await pane.boundingBox()).height > a.height+70);
      await liveWork.getByText('150',{exact:true}).waitFor();
      const input=await page.locator('.ask-input').boundingBox();
      assert.ok(input.y>=a.y && input.y+input.height<=page.viewportSize().height);
      await pane.getByLabel('恢复分屏').click();
    }
    assert.ok(await page.locator('.ask').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    await pane.getByLabel('收藏到页面').selectOption('music');
    await pane.getByLabel('取消收藏').waitFor();
    assert.equal(drum.shelf_area,'music');
    previous={...drum,preview:true};
    drum.version=2;
    drum.code_html+='<p>第二版多了一个节拍器</p>' +
      '<button id="preset"><span>选 50</span></button><input type="number" id="manual">' +
      '<input type="number" id="tempo" data-chat-state value="90">' +
      '<select id="voice" size="3" data-chat-state><option value="0" selected>鼓</option><option value="1">铃</option><option>私人文字</option></select>' +
      '<script>function pick(n){range.value=n;range.dispatchEvent(new Event("input",{bubbles:true}));' +
      'range.dispatchEvent(new Event("change",{bubbles:true}))}preset.onclick=()=>pick(50);' +
      'manual.oninput=()=>pick(manual.value)</script>';
    await liveWork.locator('#delayMs').focus();
    await page.evaluate(()=>window.dispatchEvent(new CustomEvent('hakoniwa:resource-changed',{detail:{collection:'sanctuary',slug:'offbeat'}})));
    await page.waitForTimeout(200);
    assert.equal(await liveWork.getByText('第二版多了一个节拍器').count(),0);
    await page.locator('.ask-input').focus();
    await liveWork.getByText('第二版多了一个节拍器').waitFor();
    await liveWork.getByText('150',{exact:true}).waitFor();
    if(process.env.SHOT_DIR) await page.screenshot({path:path.join(process.env.SHOT_DIR,'work-'+width+'.png')});
    await pane.getByText('看上一版').click();
    await liveWork.locator('#delayMs').waitFor();
    assert.equal(await liveWork.getByText('第二版多了一个节拍器').count(),0);
    await liveWork.locator('#delayMs').press('Home');
    await pane.getByText('回到新版').click();
    await liveWork.getByText('150',{exact:true}).waitFor();
    await liveWork.locator('#delayMs').press('ArrowLeft');
    await liveWork.getByText('100',{exact:true}).waitFor();
    assert.equal(await pane.count(),1);
    await pane.getByLabel('回到正文').click();
    await groove.getByText('100',{exact:true}).waitFor();
    assert.equal(await page.locator('.ask-topic').count(),0);
    await page.reload();
    if(width<=760) await page.getByRole('button',{name:'对话列表',exact:true}).click();
    await page.getByRole('button',{name:'收藏的作品',exact:true}).click();
    await page.locator('.ask-saved-list').getByText(drum.title,{exact:true}).click();
    await liveWork.getByText('100',{exact:true}).waitFor();
    // 快捷按钮和配对数字框都会由作品脚本改动滑块，只有真正的用户手势可以提交。
    const changes=[];
    page.on('request',r=>{
      if(r.method()==='PUT' && r.url().endsWith('/kv/chat_controls'))
        changes.push(JSON.parse(r.postDataJSON().value).controls);
    });
    const preset=liveWork.locator('#preset');
    const voice=liveWork.locator('#voice');
    const choiceSaved = page.waitForResponse(r=>r.request().method()==='PUT' && r.url().endsWith('/kv/chat_controls')
      && JSON.parse(r.request().postDataJSON().value).controls?.voice === 1);
    await voice.press('ArrowDown');
    assert.ok((await choiceSaved).ok());
    await voice.press('ArrowDown');
    assert.equal(await voice.inputValue(),'私人文字');
    await preset.evaluate(el=>el.click());
    await liveWork.getByText('50',{exact:true}).waitFor();
    await liveWork.locator('#delayMs').evaluate(el=>el.value='100');
    await liveWork.getByText('选 50').click();
    // 让前一个保存晚于追问，验证发送取的是眼前的数值。串行写入另等最后一次 PUT 回执。
    let finishManual;
    holdManualSave = new Promise(resolve=>{finishManual=resolve});
    const tempoSaved = page.waitForResponse(r=>r.request().method()==='PUT' && r.url().endsWith('/kv/chat_controls')
      && JSON.parse(r.request().postDataJSON().value).controls?.tempo === 115);
    await liveWork.locator('#manual').fill('150');
    await liveWork.locator('#tempo').fill('115');
    await page.locator('.ask-input').fill('【验收】按现在的数值继续');
    const posted=page.waitForResponse(r=>r.url().endsWith('/42/messages') && r.request().method()==='POST');
    await page.locator('.ask-send').click();
    await posted;
    finishManual();
    assert.deepEqual(sent.at(-1).kit_snapshot,{id:7,slug:'offbeat',version:2,state:{delayMs:150,tempo:115,voice:1}});
    assert.ok((await tempoSaved).ok());
    assert.deepEqual(changes,[{voice:1},{delayMs:50},{delayMs:150},{tempo:115}]);
    await page.locator('.ask-topic-x').click();
    await pane.waitFor({state:'detached'});
    drum.code_html=originalHtml;
    assert.deepEqual(errors,[]);
    console.log(width,'inline web audio, state 150, follow-up, second object, reload and link isolation passed');
    await context.close();
  }
} finally { await browser.close(); }
