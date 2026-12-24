const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const input = require("node:readline").createInterface({input:process.stdin});
const lines = input[Symbol.asyncIterator]();
const read = async()=>JSON.parse((await lines.next()).value);

(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.TEST_BROWSER});
  try {
    const html=await read();
    const context=await browser.newContext({viewport:{width:1280,height:820},offline:true});
    const host=await context.newPage();
    host.setDefaultTimeout(8000);
    const errors=[];
    host.on("pageerror",err=>errors.push(err.message));
    host.on("request",r=>errors.push("Unexpected network request "+r.url()));
    let hold=null;
    await host.exposeFunction("action", async args=>{
      if(args.op==="projects") return {_meta:{review:{
        default:"test",choices:{test:"project"},focus:"11111111-1111-1111-1111-111111111111"
      }}};
      if(args.op==="list" && hold) await hold();
      process.stdout.write(JSON.stringify(args)+"\n");
      return read();
    });
    await host.addInitScript(()=>{
      const every=window.setInterval;
      window.setInterval=(fn,ms,...args)=>{
        if(ms===7000) window.testPoll=fn;
        return every(fn,ms,...args);
      };
      let copied="";
      Object.defineProperty(navigator,"clipboard",{value:{
        writeText:async text=>{copied=text;},readText:async()=>copied
      }});
    });
    await host.setContent('<style>body{margin:0}iframe{border:0;width:100%;height:100vh}</style><iframe></iframe>');
    async function openPanel(thread,allow=true) {
      await host.evaluate(({html,thread,allow})=>{
        const frame=document.querySelector("iframe");
        window.sent=[];
        window.onmessage=async event=>{
          const {method,id,params}=event.data;
          if(method==="ui/notifications/initialized" && thread)
            event.source.postMessage({jsonrpc:"2.0",method:"ui/notifications/tool-input",
              params:{arguments:{checkout:"test",chat:"A",thread}}},"*");
          if(!id) return;
          let result;
          if(method==="ui/initialize")
            result={hostCapabilities:allow?{experimental:{"openai/files":{}}}:{}};
          else if(method==="tools/call") result=await window.action(params.arguments);
          else {
            window.sent.push({method,params});
            result=window.decline?{isError:true}:{};
          }
          event.source.postMessage({jsonrpc:"2.0",id,result},"*");
        };
        frame.srcdoc=html;
      },{html,thread,allow});
      const panel=host.frames()[1];
      await panel.waitForSelector("#chats button");
      return panel;
    }
    const assertRequest=async panel=>{
      const path=await panel.locator("#files details").nth(1).getAttribute("data-file");
      assert.ok(path.replaceAll("\\","/").endsWith("/lib/extra.py"));
      assert.deepEqual(await host.evaluate(()=>window.sent),[{method:"openai/files/open",params:{path}}]);
    };
    const page=await openPanel("22222222-2222-2222-2222-222222222222");
    await page.waitForSelector(".cell");
    assert.equal(await page.locator("#chats button").count(),3);
    assert.equal(await page.locator("#name").innerText(),"Chat A");
    assert.equal(await page.locator("#bullets li").count(),1);
    assert.equal(await page.locator("#summary summary").innerText(),"All chat changes summary");
    assert.ok(!await page.locator("#bullets").isVisible());
    await page.click("#summary summary");
    assert.ok(await page.locator("#bullets").isVisible());
    await page.click("#summary summary");
    await page.hover("#help");
    await page.waitForFunction(()=>document.getElementById("prompt").innerText.includes("+second"));
    assert.equal(await page.locator("#agentModel").innerText(),"GPT-6.2 Sol · High");
    assert.match(await page.locator("#prompt").innerText(),/Never commit directly/);
    await host.keyboard.press("Escape");
    assert.ok(!await page.locator("#tip").isVisible());
    assert.ok(!await page.locator("dialog[open]").count());
    await page.click("#toggle");
    assert.ok(!await page.locator("#sidebar").isVisible());
    await page.click("#toggle");
    for (const theme of ["light","slate","midnight","classic"]) {
      await page.selectOption("#theme",theme);
      assert.equal(await page.locator("html").getAttribute("data-theme"),theme);
    }
    await page.click("#tree button[title='lib/extra.py']");
    const file=page.locator("#files details").nth(1);
    await file.locator(".native").click();
    await host.waitForFunction(()=>window.sent.length===1);
    await assertRequest(page);
    assert.equal(await page.locator("#name").innerText(),"Chat A");
    assert.equal(await context.pages().length,1);
    const clipboard=()=>page.evaluate(()=>navigator.clipboard.readText());
    await file.locator("summary .copy").click();
    await page.waitForFunction(async()=> (await navigator.clipboard.readText()).endsWith("extra.py"));
    const path=await clipboard();
    assert.ok(path.includes("lib"));
    await file.locator(".cell.added .copy").first().click();
    await page.waitForFunction(async()=> (await navigator.clipboard.readText()).endsWith("extra.py:1"));
    await file.evaluate(node=>{
      const [a,b]=node.querySelectorAll(".added code");
      window.getSelection().setBaseAndExtent(b.firstChild,3,a.firstChild,0);
    });
    await page.click("#range");
    await page.waitForFunction(async()=> (await navigator.clipboard.readText()).endsWith("extra.py:1-2"));
    assert.equal(await clipboard(),path+":1-2");
    await page.evaluate(()=>window.getSelection().removeAllRanges());
    // Hold the periodic refresh open. Preview clicks must still work.
    let release,signal;
    const held=new Promise(done=>release=done);
    const started=new Promise(done=>signal=done);
    hold=async()=>{signal();await held;};
    await page.evaluate(()=>window.testPoll());
    await started;
    await page.click("#commit");
    await page.waitForSelector("dialog[open]");
    hold=null;
    release();
    assert.equal(await page.locator("#paths li").count(),2);
    await page.click("#cancel");
    await page.click('[data-key="last"]');
    await page.waitForSelector(".removed");
    assert.match(await page.locator("#files").textContent(), /first/);
    assert.match(await page.locator("#files").textContent(), /second/);
    await page.fill("#search","extra");
    assert.equal(await page.locator("#files details").count(),1);
    await page.fill("#search","");
    await page.click("#expand");
    assert.equal(await page.locator("#files details[open]").count(),2);
    await page.click("#mark");
    await page.waitForSelector("#files .empty");
    await page.selectOption("#history",{index:1});
    await page.waitForSelector(".cell");
    assert.equal(await page.locator("#files details").count(),2);
    assert.ok(await page.locator("#mark").isDisabled());
    await page.click('[data-key="base"]');
    await page.selectOption("#mode","Unified");
    await page.waitForSelector(".cell");
    for(const width of [1280,730,390]){
      await host.setViewportSize({width,height:840});
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    }
    await host.reload();
    await host.setContent('<iframe style="width:360px;height:700px"></iframe>');
    const frame=await openPanel(null);
    await frame.locator(".cell").first().waitFor({timeout:9000});
    assert.equal(await frame.locator("#name").innerText(),"Chat B");
    await frame.locator("#chats button").filter({hasText:"Chat A"}).click();
    await frame.locator("#tree .leaf").nth(1).waitFor({timeout:9000});
    assert.equal(await frame.locator("#name").innerText(),"Chat A");
    await host.evaluate(()=>{window.decline=true;});
    await frame.locator("#files .native").nth(1).click();
    await frame.getByText(/Open file failed/).waitFor();
    await assertRequest(frame);
    assert.equal(await frame.locator("#name").innerText(),"Chat A");
    const noFiles=await openPanel(null,false);
    await noFiles.locator("#files summary").first().waitFor();
    assert.equal(await noFiles.locator("#files .native").count(),0);
    assert.deepEqual(await host.evaluate(()=>window.sent),[]);
    assert.deepEqual(errors,[]);
  } finally {
    input.close();
    process.stdin.pause();
    await browser.close();
  }
})().catch(error=>{console.error(error.message.slice(0,350));process.exitCode=1;});
