const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const input = require("node:readline").createInterface({input:process.stdin});
const lines = input[Symbol.asyncIterator]();
const read = async()=>JSON.parse((await lines.next()).value);

(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.TEST_BROWSER});
  try {
    const html=await read();
    const context=await browser.newContext({viewport:{width:1280,height:820},offline:true,colorScheme:"light"});
    const host=await context.newPage();
    host.setDefaultTimeout(8000);
    const errors=[];
    host.on("pageerror",err=>errors.push(err.message));
    host.on("request",r=>errors.push("Unexpected network request "+r.url()));
    let hold=null,legacy=false;
    await host.exposeFunction("action", async args=>{
      if(args.op==="projects") return {_meta:{review:{
        default:"test",choices:{test:"project"},focus:"11111111-1111-1111-1111-111111111111"
      }}};
      if(args.op==="list" && hold) await hold();
      if(legacy && args.op==="file") delete args.context;
      if(legacy) assert.notEqual(args.op,"context");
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
    const original=async panel=>{
      assert.equal(await panel.locator("#theme").inputValue(),"classic");
      assert.equal(await panel.evaluate(()=>getComputedStyle(document.body).backgroundColor),"rgb(18, 26, 32)");
    };
    await original(page);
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
    await page.locator("#chats button").filter({hasText:"Chat C"}).click();
    await page.click('[data-key="last"]');
    const gap=n=>page.locator(".gap").filter({hasText:n+" hidden lines"});
    const line=(n,side="new")=>page.locator('.cell[data-side="'+side+'"][data-line="'+n+'"]');
    const numbers=()=>page.locator('.cell[data-side="new"]').evaluateAll(cells=>cells.map(c=>Number(c.dataset.line)));
    await gap(59).waitFor();
    assert.equal(await page.locator("#context").inputValue(),"5");
    assert.equal(await page.locator("#step").inputValue(),"20");
    assert.equal(await page.locator(".gap").count(),3);
    assert.equal(await line(33).count(),1);
    assert.equal(await line(34).count(),0);
    assert.equal(await line(93).count(),1);
    await gap(59).getByText("↓ 20").click();
    await gap(39).waitFor();
    assert.equal(await line(53).locator("code").textContent(),"line 52");
    assert.equal(await line(54).count(),0);
    await page.selectOption("#step","10");
    await gap(39).getByText("↑ 10").click();
    await gap(29).waitFor();
    assert.equal(await line(83).locator("code").textContent(),"line 82");
    await page.selectOption("#mode","Split");
    assert.equal(await line(82,"old").locator("code").textContent(),"line 82");
    await gap(29).getByText("Expand all").click();
    await line(63).waitFor();
    assert.equal(await page.locator(".gap").count(),2);
    await page.selectOption("#step","20");
    await gap(21).getByText("↑ 20").click();
    await page.locator(".gap").filter({hasText:"1 hidden line above"}).getByText("↑ 1").click();
    await line(1).waitFor();
    await page.selectOption("#step","10");
    await gap(528).getByText("Expand all").click();
    await line(631).waitFor();
    const complete=Array.from({length:631},(_,i)=>i+1);
    assert.deepEqual(await numbers(),complete);
    await page.selectOption("#mode","Unified");
    assert.deepEqual(await numbers(),complete);
    assert.equal(await page.locator(".gap").count(),0);
    for(const width of [390,730,1280]){
      await host.setViewportSize({width,height:820});
      await page.evaluate(()=>window.scrollTo(0,document.documentElement.scrollHeight));
      await page.waitForFunction(()=>scrollY>100 && document.getElementById("diffBar").getBoundingClientRect().top===0);
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
      for(const id of ["mode","context","step"]) assert.ok(await page.locator("#diffBar #"+id).isVisible());
    }
    await page.selectOption("#context","10");
    await gap(49).waitFor();
    assert.equal(await line(38).count(),1);
    assert.equal(await line(39).count(),0);
    await page.selectOption("#context","0");
    await gap(69).waitFor();
    assert.deepEqual(await numbers(),[27,28,98]);
    await page.selectOption("#context","50");
    await line(63).waitFor();
    assert.equal(await page.locator(".gap").count(),1);
    await gap(483).getByText("↓ 10").click();
    await gap(473).waitFor();
    assert.equal(await line(158).count(),1);
    await page.selectOption("#step","100");
    for(const left of [473,373,273,173]) await gap(left).getByText("↓ 100").click();
    await gap(73).getByText("↓ 73").click();
    await line(631).waitFor();
    assert.deepEqual(await numbers(),complete);
    assert.deepEqual(await host.evaluate(()=>window.sent.length),1);
    await page.selectOption("#theme","light");
    await host.emulateMedia({colorScheme:"dark"});
    await host.reload();
    await host.setContent('<iframe style="width:360px;height:700px"></iframe>');
    const frame=await openPanel(null);
    await original(frame);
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
    // Simulate a panel reopened while the original four-line server is still running.
    legacy=true;
    const mixed=await openPanel(null);
    await mixed.locator("#compat").waitFor();
    assert.ok(await mixed.locator("#context").isDisabled());
    assert.equal(await mixed.locator("#context").inputValue(),"4");
    assert.ok(await mixed.locator("#step").isDisabled());
    await mixed.locator("#chats button").filter({hasText:"Chat C"}).click();
    await mixed.click('[data-key="last"]');
    await mixed.getByText("22 hidden lines above").waitFor();
    const missing=mixed.locator(".gap").filter({hasText:"61 hidden lines"});
    await missing.getByText("Open file").waitFor();
    assert.equal(await mixed.locator(".gap").count(),2);
    assert.equal(await mixed.locator(".gap button").count(),2);
    assert.deepEqual(await host.evaluate(()=>window.sent),[]);
    legacy=false;
    await mixed.click("#refresh");
    await mixed.locator("#compat").waitFor({state:"hidden"});
    assert.ok(await mixed.locator("#context").isEnabled());
    assert.ok(await mixed.locator("#step").isEnabled());
    assert.deepEqual(errors,[]);
  } finally {
    input.close();
    process.stdin.pause();
    await browser.close();
  }
})().catch(error=>{console.error(error.message.slice(0,350));process.exitCode=1;});
