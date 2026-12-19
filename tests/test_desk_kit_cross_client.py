"""同库双端验收。使用一次性测试库，KIT_SIMULATOR_ID 由已选的本地测试设备提供。"""
import asyncio
import os
import socket
from pathlib import Path

import pytest
import uvicorn
from test_plain_chat import Gateway, chat_clean, new_thread, say, started, read, done_message, running, use_fake_brain
from hakoniwa import nijika_mcp, server
from hakoniwa.auth import Principal

ROOT = Path(__file__).resolve().parents[1]
JS = """
import assert from 'node:assert/strict';
import {launchChromium} from './tests/_playwright_helper.mjs';
const [url, tid, mode] = process.argv.slice(1);
const browser = await launchChromium();
try {
    const page = await browser.newPage();
    await page.route(url + '/_lab', r => r.fulfill({contentType:'text/html', body:
        '<div class="hk-space-root is-chat-summoned"></div><script type="module">' +
        'import {createOmniConverse} from "/static/space/omni-converse.js";' +
        'const omni=createOmniConverse();document.querySelector("div").append(omni.root);await omni.openThread('+tid+');</script>'}));
    await page.goto(url+'/_lab');
    const kit = page.locator('hk-inline-kit');
    const box = kit.locator('input[type=checkbox]');
    await box.waitFor({state:'attached',timeout:8000});
    assert.equal(await box.isChecked(),false);
    if (mode === 'write') {
        const stored = page.waitForResponse(r => r.request().method()==='PUT' && r.url().endsWith('/kv/kit_state'));
        await box.evaluate(e => e.click());
        assert.equal((await stored).ok(), true);
    } else {
        assert.equal(await kit.locator('.sp-kit-title').textContent(),'第二版');
    }
} finally {await browser.close();}
"""

async def run(*cmd, cwd=ROOT, extra=None):
    p = await asyncio.create_subprocess_exec(*cmd, cwd=cwd, env=os.environ | (extra or {}),
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        raw, _ = await asyncio.wait_for(p.communicate(), 300)
    except TimeoutError:
        p.kill()
        await p.wait()
        raise
    txt = raw.decode(errors='replace')
    assert p.returncode == 0, txt[-5000:]
    return txt

@pytest.mark.skipif(not os.environ.get("KIT_SIMULATOR_ID"), reason="未选择联调用 iOS 模拟器")
@pytest.mark.asyncio(loop_scope="session")
async def test_same_object(chat_clean, settings, monkeypatch, tmp_path):
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    sock.listen()
    port = sock.getsockname()[1]
    addr = f'http://127.0.0.1:{port}'
    config = settings.model_copy(update={'allowed_hosts':f'testserver,127.0.0.1:{port},127.0.0.1'})
    async with running(config, monkeypatch, Gateway()) as ac:
        app = ac._transport.app
        http = uvicorn.Server(uvicorn.Config(app, lifespan='off', log_level='warning', access_log=False))
        runner = asyncio.create_task(http.serve(sockets=[sock]))
        try:
            while not http.started:
                if runner.done():
                    await runner
                    pytest.fail("本机测试端点未启动")
                await asyncio.sleep(0.01)
            fake = use_fake_brain(monkeypatch)
            tid = await new_thread(ac)
            first = say(ac,tid,'做一份阅读清单')
            rid = (await started(fake,1))['run']
            who = Principal('owner','lab')
            kit = (await nijika_mcp.nijika_sanctuary_op(server.state,who,op='create',slug='cross-client',kind='mini_tool',
                title='阅读',placement='desk',widget_type='checklist',widget_spec={'title':'阅读','items':[{'id':'read','label':'读完'}]}))['created']
            ui = {'label':'制作清单','ok':True,'ui':{'kind':'creation','id':kit['slug']}}
            fake.runs[rid]['tool_log'] = [ui]
            fake.finish(rid,answer='在这里')
            parent = done_message(await read(first))
            assert {'type':'page','slug':kit['slug']} in parent['parts']
            await run('node','--input-type=module','-e',JS,addr,str(tid),'write')
            changed = (await nijika_mcp.nijika_sanctuary_op(server.state,who,op='update',slug=kit['slug'],
                       base_version=1,patch=True,widget_spec={'title':'第二版'}))['updated']
            assert changed['version'] == 2
            result = await run('xcodebuild','test','-project','Hibi.xcodeproj','-scheme','Hibi','-destination',
                'platform=iOS Simulator,id='+os.environ['KIT_SIMULATOR_ID'],
                '-only-testing:HibiTests/SpaceChatAndDeskTests/testResumeBrowserKitAgainstSharedLoopbackServer',
                '-parallel-testing-enabled','NO','-derivedDataPath',os.environ.get('KIT_DERIVED_DATA', str(tmp_path/'build')),
                'CODE_SIGNING_ALLOWED=NO',
                cwd=ROOT/'clients/ios', extra={'TEST_RUNNER_KIT_TEST_PORT':str(port),'TEST_RUNNER_KIT_TEST_THREAD':str(tid)})
            assert 'Executed 1 test, with 0 failures' in result and "testResumeBrowserKitAgainstSharedLoopbackServer]' passed" in result
            await run('node','--input-type=module','-e',JS,addr,str(tid),'restore')
            print('Chrome -> PG (checked), versioned partial update -> iOS Simulator restored same thread, object and state; iOS -> PG (unchecked) -> fresh Chrome restored version 2.')
        finally:
            http.should_exit = True
            await runner
            sock.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_marked_html_controls_follow_owner_input(chat_clean, settings, monkeypatch):
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    sock.listen()
    port = sock.getsockname()[1]
    url = f'http://127.0.0.1:{port}'
    config = settings.model_copy(update={'allowed_hosts':f'testserver,127.0.0.1:{port},127.0.0.1'})
    async with running(config, monkeypatch, Gateway()) as ac:
        http = uvicorn.Server(uvicorn.Config(ac._transport.app,lifespan='off',log_level='warning',access_log=False))
        runner = asyncio.create_task(http.serve(sockets=[sock]))
        try:
            while not http.started:
                if runner.done(): await runner
                await asyncio.sleep(.01)
            tid = await new_thread(ac)
            for slug in ('price-a','price-b'):
                await nijika_mcp.nijika_sanctuary_op(server.state,Principal('owner','lab'),op='create',slug=slug,
                    kind='mini_tool',title=slug,placement='library',code_html='<label>人数<input data-chat-state id="people" type="range" min="2" max="12" value="7"></label><input type="range" id="local" value="3">')
            print(await run('node','tests/sandbox_reader.mjs',url,str(tid)))
            if sim := os.environ.get('KIT_SIMULATOR_ID'):
                await nijika_mcp.nijika_sanctuary_op(
                    server.state, Principal('owner','lab'), op='update', slug='price-b',
                    base_version=1, code_html='<p>第二版</p>')
                result = await run('xcodebuild','test','-project','Hibi.xcodeproj','-scheme','Hibi','-destination',
                    'platform=iOS Simulator,id='+sim,'-only-testing:HibiTests/SpaceChatAndDeskTests/testRestoreSandboxSelectionFromBrowser',
                    '-parallel-testing-enabled','NO','-derivedDataPath',os.environ['KIT_DERIVED_DATA'],'CODE_SIGNING_ALLOWED=NO',
                    cwd=ROOT/'clients/ios',extra={'TEST_RUNNER_KIT_TEST_PORT':str(port)})
                assert "testRestoreSandboxSelectionFromBrowser]' passed" in result
                print(await run('node','tests/sandbox_reader.mjs',url,str(tid),'restore-ios'))
        finally:
            http.should_exit=True
            await runner
            sock.close()
