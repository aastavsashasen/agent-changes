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
    await host.clock.install();
    host.setDefaultTimeout(8000);
    const errors=[];
    host.on("pageerror",err=>errors.push(err.message));
    host.on("request",r=>errors.push("Unexpected network request "+r.url()));
    let legacy=false,delayNextLoad,controls=false,colors=false,textOnly=false,jobResult;
    const loads=[];
    await host.exposeFunction("action", async args=>{
      if(colors && args.op==="projects") return {_meta:{review:{default:"colors",choices:{colors:"project"},focus:"demo",refreshUpdates:!textOnly}}};
      if(controls && args.op==="projects") return {_meta:{review:{default:"controls",choices:{controls:"project"},focus:"owner",refreshUpdates:true}}};
      if(args.op==="projects") return {_meta:{review:{
        default:"test",choices:{test:"project"},focus:"11111111-1111-1111-1111-111111111111",refreshUpdates:true
      }}};
      if(args.op==="list" || args.op==="refresh") loads.push(args.op);
      // Exercise completion without a model call or a Git write.
      if(args.op==="confirm") return {_meta:{review:{job:"simulation"}}};
      if(args.op==="job") return {_meta:{review:await jobResult}};
      if(legacy && args.op==="file") delete args.context;
      if(legacy) assert.notEqual(args.op,"context");
      process.stdout.write(JSON.stringify(args)+"\n");
      const result=await read();
      // Old services can serve the updated panel files with pre-update responses.
      if(textOnly) {
        assert.ok(!args.panelVersion);
        if(args.op==="refresh") delete result._meta.review.serviceVersion;
        if(args.op==="file") delete result._meta.review.colors;
        if(args.op==="context") assert.ok(Array.isArray(result._meta.review));
      }
      if(args.op==="refresh" && delayNextLoad) {
        const delay=delayNextLoad;
        delayNextLoad=null;
        await delay(result._meta.review,result._meta,args);
      }
      return result;
    });
    await host.addInitScript(()=>{
      let copied="";
      Object.defineProperty(navigator,"clipboard",{value:{
        writeText:async text=>{copied=text;},readText:async()=>copied
      }});
    });
    await host.setContent('<style>body{margin:0}iframe{border:0;width:100%;height:100vh}</style><iframe></iframe>');
    async function openPanel(thread,allow=true,template=html) {
      await host.evaluate(({html,thread,allow})=>{
        const frame=document.querySelector("iframe");
        window.sent=[];
        window.connections=0;
        window.onmessage=async event=>{
          const {method,id,params}=event.data;
          if(method==="ui/notifications/initialized" && thread)
            event.source.postMessage({jsonrpc:"2.0",method:"ui/notifications/tool-input",
              params:{arguments:{checkout:"test",chat:"A",thread}}},"*");
          if(!id) return;
          let result;
          if(method==="ui/initialize") {
            window.connections++;
            result={hostCapabilities:allow?{experimental:{"openai/files":{}}}:{}};
          } else if(method==="tools/call") result=await window.action(params.arguments);
          else {
            window.sent.push({method,params});
            result=window.decline?{isError:true}:{};
          }
          event.source.postMessage({jsonrpc:"2.0",id,result},"*");
        };
        frame.srcdoc=html;
      },{html:template,thread,allow});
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
    assert.deepEqual(loads,["refresh"]);
    const original=async panel=>{
      assert.equal(await panel.locator("#theme").inputValue(),"classic");
      assert.equal(await panel.evaluate(()=>getComputedStyle(document.body).backgroundColor),"rgb(18, 26, 32)");
    };
    await original(page);
    // ChatGPT may set the host root to light, including after startup.
    await page.evaluate(()=>{document.documentElement.dataset.theme="light";});
    await original(page);
    await page.focus("#keys");
    await page.hover("#keys");
    await page.locator("#shortcuts").waitFor();
    assert.equal(await page.locator("#bindings kbd").count(),12);
    await host.keyboard.press("Escape");
    assert.ok(!await page.locator("#shortcuts").isVisible());
    await host.keyboard.press("?");
    await page.locator("#shortcuts").waitFor();
    await page.click("#hideKeys");
    await page.focus("#files details:first-child summary");
    await host.keyboard.press("j");
    await page.locator('#files details[data-path="lib/extra.py"][open] .cell').first().waitFor();
    await host.keyboard.press("v");
    await page.getByText("1 / 2 reviewed",{exact:true}).waitFor();
    await host.keyboard.press("h");
    assert.equal(await page.locator("#files details").count(),1);
    await host.keyboard.press("h");
    await page.locator('.fileReview[aria-pressed="true"]').click();
    await page.getByText("0 / 2 reviewed",{exact:true}).waitFor();
    await page.focus("#keys");
    await host.keyboard.press("/");
    await host.keyboard.type("vjh");
    assert.equal(await page.locator("#search").inputValue(),"vjh");
    await page.fill("#search","");
    await host.keyboard.press("Escape");
    const settingTips=async panel=>{
      // Keyboard events belong to the panel only after focus enters the iframe.
      await panel.focus("#mode");
      const settings=[
        ["View","viewTip",/side by side.*one column/],
        ["Context","contextTip",/unchanged lines.*before and after/],
        ["Expand by","stepTip",/hidden lines.*↑ or ↓/]
      ];
      for(const [label,id,description] of settings){
        const button=panel.getByRole("button",{name:"About "+label,exact:true});
        assert.equal(await button.getAttribute("aria-describedby"),id);
        await button.hover();
        const tip=panel.locator("#"+id);
        await tip.waitFor();
        assert.match(await tip.innerText(),description);
        assert.equal(await panel.locator('#diffBar [role=tooltip]:visible').count(),1);
        assert.ok(await tip.evaluate(e=>{
          const box=e.getBoundingClientRect();
          const zoom=document.getElementById("zoom").getBoundingClientRect();
          return box.left>=0 && box.right<=innerWidth && box.bottom<=innerHeight && box.top>=zoom.bottom;
        }));
      }
      await host.keyboard.press("Escape");
      assert.equal(await panel.locator('#diffBar [role=tooltip]:visible').count(),0,"Escape closes the setting tip");
    };
    await settingTips(page);
    await page.focus('[aria-label="About Context"]');
    await page.locator("#contextTip").waitFor();
    await host.keyboard.press("Tab");
    assert.ok(!await page.locator("#contextTip").isVisible());
    await page.click('[aria-label="About View"]');
    await page.locator("#viewTip").waitFor();
    await page.hover("#viewTip");
    await page.hover("#name");
    await page.locator("#viewTip").waitFor({state:"hidden"});
    assert.deepEqual(await host.evaluate(()=>window.sent),[]);
    assert.ok(!await page.locator("#tip").isVisible());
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
      assert.equal(await page.locator("body").getAttribute("data-ac-theme"),theme);
      if(theme==="light") assert.equal(await page.evaluate(()=>getComputedStyle(document.body).backgroundColor),"rgb(255, 255, 255)");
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
    await page.click("#commit");
    await page.waitForSelector("dialog[open]");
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
    await page.waitForFunction(()=>document.getElementById("history").options.length===2);
    assert.equal(await page.locator("#files details[open]").count(),2);
    assert.deepEqual(loads,["refresh"]);
    await page.click('[data-key="reviewed"]');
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
    await page.getByRole("heading",{name:"Chat C",exact:true}).waitFor();
    assert.deepEqual(loads,["refresh","refresh"]);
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
      await settingTips(page);
    }
    // B gained a file while C's diff was being expanded. Replayed launch
    // messages, elapsed time and visibility changes must leave C untouched.
    const peer=page.locator("#chats button").filter({hasText:"Chat B"});
    assert.match(await peer.innerText(),/1 file/);
    const y=await page.evaluate(()=>window.scrollY);
    assert.ok(y>100);
    const tail=await line(631).elementHandle();
    await host.evaluate(()=>{
      const target=document.querySelector("iframe").contentWindow;
      const focus={checkout:"test",chat:"A"};
      target.postMessage({jsonrpc:"2.0",method:"ui/notifications/tool-input",params:{arguments:focus}},"*");
      target.postMessage({jsonrpc:"2.0",method:"ui/notifications/tool-result",params:{_meta:{focus}}},"*");
    });
    await page.evaluate(()=>document.dispatchEvent(new Event("visibilitychange")));
    await host.clock.fastForward(21000);
    await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>done())));
    assert.equal(loads.length,2);
    assert.equal(await page.locator("#name").innerText(),"Chat C");
    assert.equal(await page.evaluate(()=>window.scrollY),y);
    assert.ok(await tail.evaluate(e=>e.isConnected && e.closest("details").open));
    assert.deepEqual(await numbers(),complete);
    // Clicking the current chat should still pick up peer edits, while
    // keeping the unchanged review's expanded lines.
    await page.locator("#chats button.active").click();
    await peer.getByText(/2 files/).waitFor();
    assert.equal(loads.length,3);
    assert.ok(await tail.evaluate(e=>e.isConnected && e.closest("details").open));
    assert.deepEqual(await numbers(),complete);
    // Leave a fully expanded Last turn diff for a second long file in B.
    const jump=async (title,id)=>{
      if(await page.locator("#jumpChat").isVisible()) await page.selectOption("#jumpChat",id);
      else await page.locator("#chats button").filter({hasText:title}).click();
      await page.getByRole("heading",{name:title,exact:true}).waitFor();
    };
    const bId="11111111-1111-1111-1111-111111111111";
    const openPaths=()=>page.locator("#files details[open]").evaluateAll(nodes=>nodes.map(e=>e.dataset.path));
    const at=async n=>line(n).evaluate(cell=>cell.getBoundingClientRect().top);
    const center=async n=>line(n).evaluate(cell=>cell.scrollIntoView({block:"center"}));
    await center(380);
    const firstVisible=()=>page.evaluate(()=>{
      const header=document.querySelector("#files details[open] summary").getBoundingClientRect().bottom;
      return Array.from(document.querySelectorAll('.cell[data-side="new"]'))
        .find(cell=>cell.getBoundingClientRect().bottom>header+1)?.dataset.line;
    });
    const anchor=await firstVisible();
    assert.ok(Number(anchor)>300);
    // Locator.click scrolls even a pinned button out from under the page's
    // scroll padding. Click the visible button without moving the viewport.
    const clickPinned=async id=>{
      const box=await page.locator(id).boundingBox();
      await host.mouse.click(box.x+box.width/2,box.y+box.height/2);
    };
    await clickPinned("#zoomIn");
    assert.equal(await page.locator("#zoomReset").innerText(),"100%");
    assert.ok(Math.abs(await firstVisible()-anchor)<=1,"Zoom keeps the first visible line under the toolbar");
    await clickPinned("#zoomOut");
    assert.equal(await page.locator("#zoomReset").innerText(),"90%");
    assert.ok(Math.abs(await firstVisible()-anchor)<=1);
    const cY=await page.evaluate(()=>scrollY);
    await jump("Chat B",bId);
    await page.fill("#search",".py");
    await page.locator("#files details[open] summary b").click();
    await page.click('#tree button[title="parallel.py"]');
    await page.click("#files .more");
    await center(530);
    assert.equal(await line(530).locator("code").textContent(),"parallel 530");
    const oldTop=await at(530);
    await jump("Chat C","C");
    await line(631).waitFor();
    assert.deepEqual(await openPaths(),["C.py"]);
    assert.equal(await page.locator("#scopes .active").getAttribute("data-key"),"last");
    assert.equal(await page.locator("#search").inputValue(),"");
    assert.ok(Math.abs(await page.evaluate(()=>scrollY)-cY)<=1,"restores scroll and all revealed gaps");
    // B now has an extra file before the one being read and new text on line 530.
    await jump("Chat B",bId);
    await line(530).waitFor();
    assert.equal(await page.locator("#files details").count(),3);
    assert.equal(await line(530).locator("code").textContent(),"revised 530");
    assert.ok(Math.abs(await at(530)-oldTop)<=1,"line stays put despite file reordering");
    assert.deepEqual(await openPaths(),["parallel.py"]);
    assert.equal(await page.locator("#search").inputValue(),".py");
    assert.equal(await page.locator("#tree .current").getAttribute("title"),"parallel.py");
    // The pinned picker lets a narrow panel switch chats without first scrolling up.
    await host.setViewportSize({width:390,height:820});
    await center(496);
    const narrowY=await page.evaluate(()=>scrollY);
    assert.ok(narrowY>100 && await page.locator("#jumpChat").isVisible());
    await jump("Chat A","A");
    await page.click("#expand");
    await page.click("#expand");
    assert.deepEqual(await openPaths(),[]);
    await page.locator("#projects button").filter({hasText:"linked"}).click();
    await page.getByText("linked file",{exact:true}).waitFor();
    assert.deepEqual(await openPaths(),["A.py"]);
    await jump("Chat B",bId);
    await line(530).waitFor();
    assert.ok(Math.abs(await page.evaluate(()=>scrollY)-narrowY)<=1,"narrow panel restores position");
    await jump("Chat A","A");
    await page.getByText("linked file",{exact:true}).waitFor();
    assert.deepEqual(await openPaths(),["A.py"],"last linked repository selected");
    await page.locator("#projects button").filter({hasText:"project"}).click();
    assert.deepEqual(await openPaths(),[],"all files stay collapsed");
    await jump("Chat C","C");
    await line(631).waitFor();
    await host.setViewportSize({width:1280,height:820});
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
    await frame.locator('#tree button[title="parallel.py"]').waitFor();
    await frame.locator("#chats button").filter({hasText:"Chat A"}).click();
    await frame.locator('#tree button[title="lib/extra.py"]').waitFor({timeout:9000});
    assert.equal(await frame.locator("#name").innerText(),"Chat A");
    // A late load from the first click must not take over a different chat.
    let early,release;
    const waiting=new Promise(done=>early=done);
    const held=new Promise(done=>release=done);
    delayNextLoad=()=>{early();return held;};
    await frame.locator("#chats button").filter({hasText:"Chat B"}).click();
    await waiting;
    await frame.locator("#chats button").filter({hasText:"Chat A"}).click();
    await frame.waitForFunction(()=>document.getElementById("live").innerText.includes("Hooks"));
    release();
    const switchTo=async title=>{
      await frame.locator("#chats button").filter({hasText:title}).click();
      await frame.getByRole("heading",{name:title,exact:true}).waitFor();
    };
    const notice=frame.locator("#notice");
    const approve=async()=>{
      await frame.click("#commit");
      await frame.click("#approve");
    };
    jobResult={status:"failed",message:"Review declined. Incomplete history."};
    await approve();
    await frame.getByText(jobResult.message,{exact:true}).waitFor();
    await switchTo("Chat B");
    assert.ok(await notice.isHidden(),"the decline belongs only to Chat A");
    await switchTo("Chat A");
    assert.equal(await notice.innerText(),jobResult.message);
    await frame.locator("#projects button").filter({hasText:"linked"}).click();
    assert.ok(await notice.isHidden(),"the linked repository has its own review");
    await frame.locator("#projects button").filter({hasText:"project"}).click();
    assert.equal(await notice.innerText(),jobResult.message);

    // A new review can finish while the reader is looking at another chat.
    let finishJob;
    jobResult=new Promise(done=>finishJob=done);
    await approve();
    await frame.getByText(/is checking the approved revision/).waitFor();
    await switchTo("Chat B");
    assert.ok(await notice.isHidden(),"progress stays in the originating chat");
    let duringJob;
    delayNextLoad=(_,meta,args)=>{duringJob=args;};
    await frame.click("#refresh");
    await frame.waitForFunction(()=>document.getElementById("live").innerText.includes("Hooks"));
    assert.ok(duringJob && !duringJob.panelVersion,"no panel replacement while polling a commit");
    finishJob({status:"failed",message:"Review declined. Retry later."});
    await frame.waitForSelector("#mark:enabled");
    assert.ok(await notice.isHidden(),"a late result must not appear in Chat B");
    await switchTo("Chat A");
    assert.equal(await notice.innerText(),"Review declined. Retry later.");

    // Even if the original patch returns later, a newer revision retires its result.
    delayNextLoad=snapshot=>{snapshot.chats.find(t=>t.id==="A").revision="replacement";};
    await switchTo("Chat B");
    await switchTo("Chat A");
    assert.ok(await notice.isHidden(),"a superseded revision loses its notice");

    jobResult={status:"done",commit:"abcd1234567",message:"Saved"};
    await approve();
    const beforeCommit=loads.length;
    await frame.getByText("Committed · abcd123456",{exact:true}).waitFor();
    assert.equal(await notice.innerText(),"Committed abcd123456 · Saved");
    assert.ok(await frame.locator("#commit").isDisabled());
    assert.match(await frame.locator("#chats button").filter({hasText:"Chat A"}).innerText(),/1 file/);
    assert.equal(loads.length,beforeCommit);
    assert.equal(await frame.locator("#name").innerText(),"Chat A");
    await host.evaluate(()=>{window.decline=true;});
    await frame.locator("#files .native").nth(1).click();
    await frame.getByText(/Open file failed/).waitFor();
    await assertRequest(frame);
    assert.equal(await frame.locator("#name").innerText(),"Chat A");
    await switchTo("Chat B");
    assert.ok(await notice.isHidden());
    const noFiles=await openPanel(null,false);
    await noFiles.locator("#files summary").first().waitFor();
    assert.equal(await noFiles.locator("#files .native").count(),0);
    assert.deepEqual(await host.evaluate(()=>window.sent),[]);
    // A linked repository can have different capabilities from the main one.
    delayNextLoad=snapshot=>{delete snapshot.projects.linked.fileReviews;};
    await noFiles.locator("#chats button").filter({hasText:"Chat A"}).click();
    await noFiles.getByRole("heading",{name:"Chat A",exact:true}).waitFor();
    assert.ok(await noFiles.locator("#older").isHidden());
    await noFiles.locator("#projects button").filter({hasText:"linked"}).click();
    await noFiles.locator("#older").waitFor();
    assert.equal(await noFiles.locator(".fileReview").count(),0);
    await noFiles.locator("#projects button").filter({hasText:"project"}).click();
    assert.ok(await noFiles.locator("#older").isHidden());
    assert.equal(await noFiles.locator(".fileReview").count(),2);
    // Simulate a panel reopened while the original four-line server is still running.
    legacy=true;
    const mixed=await openPanel(null);
    await mixed.locator("#compat").waitFor();
    assert.ok(await mixed.locator("#context").isDisabled());
    assert.equal(await mixed.locator("#context").inputValue(),"4");
    assert.ok(await mixed.locator("#step").isDisabled());
    await settingTips(mixed);
    await mixed.locator("#chats button").filter({hasText:"Chat C"}).click();
    await mixed.getByRole("heading",{name:"Chat C",exact:true}).waitFor();
    await mixed.click('[data-key="last"]');
    await mixed.getByText("22 hidden lines above").waitFor();
    const missing=mixed.locator(".gap").filter({hasText:"61 hidden lines"});
    await missing.getByText("Open file").waitFor();
    assert.equal(await mixed.locator(".gap").count(),2);
    assert.equal(await mixed.locator(".gap button").count(),2);
    assert.deepEqual(await host.evaluate(()=>window.sent),[]);
    legacy=false;
    const beforeRefresh=loads.length;
    await mixed.click("#refresh");
    await mixed.locator("#compat").waitFor({state:"hidden"});
    assert.equal(loads.length,beforeRefresh+1);
    assert.ok(loads.every(op=>op==="refresh"));
    assert.ok(await mixed.locator("#context").isEnabled());
    assert.ok(await mixed.locator("#step").isEnabled());
    controls=true;
    await host.setViewportSize({width:1180,height:820});
    await host.setContent('<iframe style="width:100%;height:800px"></iframe>');
    // The service can gain file review support even when the patch is unchanged.
    delayNextLoad=snapshot=>{delete snapshot.fileReviews;delete snapshot.serviceVersion;};
    const review=await openPanel(null);
    await review.locator("#older").waitFor();
    assert.match(await review.locator("#older").innerText(),/Press Refresh/);
    assert.match(await review.locator("#brand").getAttribute("title"),/Service version unknown/);
    await review.locator("#files .cell").first().waitFor();
    assert.equal(await review.locator(".fileReview, .compare").count(),0);
    const openFile=await review.locator("#files details[open]").first().getAttribute("data-path");
    const beforeRecovery=loads.length;
    await review.click("#refresh");
    await review.locator("#older").waitFor({state:"hidden"});
    assert.equal(loads.length,beforeRecovery+1);
    assert.match(await review.locator("#brand").getAttribute("title"),/Service \d+\.\d+\.\d+/);
    assert.equal(await review.locator(".fileReview").count(),2,"Refresh restores review buttons on an unchanged patch");
    assert.equal(await review.locator("#files details[open]").first().getAttribute("data-path"),openFile);
    await review.locator("#files .cell").first().waitFor();
    delayNextLoad=snapshot=>{snapshot.fileReviews=false;};
    await review.click("#refresh");
    await review.locator("#older").waitFor();
    assert.equal(await review.locator(".fileReview, .compare").count(),0,"stale actions are removed too");
    await review.click("#refresh");
    await review.click(".compare");
    await review.locator(".editPair").first().waitFor();
    assert.equal(await review.locator(".peerDiff").count(),2);
    assert.equal(await review.locator(".overlap").count(),2);
    assert.equal(await review.locator(".combined").count(),1);
    await review.click(".combined");
    assert.match(await review.locator(".combined + .edits").innerText(),/mine[\s\S]*separate/);
    await review.getByText("old.txt → renamed.txt",{exact:true}).click();
    await review.getByText("Moved without content changes.",{exact:true}).waitFor();
    assert.equal(await review.locator("#files details").count(),2);
    await review.fill("#search","old.txt");
    assert.equal(await review.locator("#files details").count(),1);
    await review.locator(".fileReview").click();
    await review.getByText("1 / 2 reviewed",{exact:true}).waitFor();
    await review.click("#refresh");
    await review.waitForFunction(()=>document.getElementById("live").innerText.includes("Hooks"));
    assert.equal(await review.locator(".fileReview").getAttribute("aria-pressed"),"true");
    await review.fill("#search","");
    await review.focus("#keys");
    await host.keyboard.press("s");
    assert.equal(await review.locator("#mode").inputValue(),"Unified");
    await host.keyboard.press("b");
    assert.ok(!await review.locator("#sidebar").isVisible());
    await host.keyboard.press("b");
    const order=await review.locator("#chats button").evaluateAll(nodes=>nodes.map(n=>n.title));
    const next=order.indexOf("owner")>0 ? "[" : "]";
    await host.keyboard.press(next);
    await review.waitForFunction(()=>document.getElementById("name").innerText!=="owner");
    await review.focus("#keys");
    await host.keyboard.press(next==="["?"]":"[");
    await review.getByRole("heading",{name:"owner",exact:true}).waitFor();
    // An already-mounted older panel updates from the real service's installed
    // component without another host handshake or a second data refresh.
    const version=html.match(/const panelVersion="([^"]+)"/)[1];
    const older=html.replaceAll(version,"0.0.1");
    const live=await openPanel(null,true,older);
    await live.locator("#files .cell").first().waitFor();
    await live.click("#zoomOut");
    await live.selectOption("#theme","slate");
    await live.selectOption("#mode","Unified");
    await live.click("#files details[open] summary b");
    await live.fill("#search","common");
    await live.click("#files details[open] summary b");
    await live.click("#summary summary");
    const initial=loads.length;
    delayNextLoad=(_,meta)=>{meta.component="<html>partial update</html>";};
    await live.click("#refresh");
    await live.getByText(/Incomplete AC update/).waitFor();
    assert.match(await live.locator("#brand").getAttribute("title"),/Agent Changes 0\.0\.1/);
    await live.click("#refresh");
    await live.getByText("Updated AC to "+version,{exact:true}).waitFor();
    assert.equal(await live.locator("#brand").getAttribute("title"),"Agent Changes "+version+" · Service "+version);
    assert.equal(await live.locator("#theme").inputValue(),"slate");
    assert.equal(await live.locator("#zoomReset").innerText(),"80%");
    assert.equal(await live.locator("#mode").inputValue(),"Unified");
    assert.equal(await live.locator("#search").inputValue(),"common");
    assert.equal(await live.locator("#files details[open]").count(),0);
    assert.equal(await live.locator("#summary[open]").count(),1);
    assert.equal(await live.locator("#progress").innerText(),"1 / 2 reviewed");
    assert.equal(await host.evaluate(()=>window.connections),1);
    assert.equal(loads.length,initial+2);
    assert.deepEqual(await host.evaluate(()=>window.sent),[]);
    await live.focus("#keys");
    await host.keyboard.press("b");
    assert.ok(!await live.locator("#sidebar").isVisible());
    await live.click("#refresh");
    await live.getByText(/Up to date locally/).waitFor();
    assert.equal(await live.locator("#acRoot").count(),1);
    // Give the offline srcdoc panel a persistent store, as in a desktop tab.
    await host.addInitScript(()=>{
      Object.defineProperty(window,"localStorage",{value:{
        getItem:key=>parent.settings?.[key] ?? null,
        setItem:(key,val)=>{(parent.settings??={})[key]=String(val);}
      }});
    });
    colors=true;
    async function checkColors() {
      const sample=await openPanel(null);
      await sample.click('[data-key="last"]');
      await sample.selectOption("#context","1");
      await sample.selectOption("#mode","Split");
      const py=sample.locator('#files details[data-path="app.py"]');
      await py.locator(".gap").filter({hasText:"13 hidden lines"}).waitFor();
      const added=py.locator('.added[data-line="19"] code');
      assert.equal(await added.textContent(),'        return render("🐱<img src=x>", 42)  # example');
      assert.equal(await py.locator("img").count(),0);
      if(textOnly) assert.match(await sample.locator("#brand").getAttribute("title"),/Service version unknown/);
      assert.equal(await py.locator(".removed .tok-type").innerText(),"Old");
      assert.equal(await py.locator(".added .tok-type").innerText(),"Report");
      assert.equal(await py.locator(".added .tok-decorator").innerText(),"@staticmethod");
      assert.equal(await added.locator(".tok-function").innerText(),"render");
      assert.equal(await added.locator(".tok-keyword").innerText(),"return");
      assert.equal(await added.locator(".tok-number").innerText(),"42");
      for(const theme of ["classic","light","slate","midnight"]) {
        await sample.selectOption("#theme",theme);
        const palette=await added.locator("span").evaluateAll(nodes=>nodes.map(n=>getComputedStyle(n).color));
        assert.equal(new Set(palette).size,5,"keyword, function, string, number and comment in "+theme);
      }
      await py.locator(".gap").getByText("Expand all").click();
      await py.locator('.cell[data-line="8"][data-side="old"] .tok-comment').waitFor();
      await sample.selectOption("#mode","Unified");
      await py.locator('.cell[data-line="8"][data-side="new"] .tok-comment').waitFor();
      await py.evaluate(node=>{
        const a=node.querySelector(".added .tok-function"), b=node.querySelector(".added .tok-comment");
        window.getSelection().setBaseAndExtent(a.firstChild,0,b.firstChild,0);
      });
      await sample.click("#range");
      assert.match(await sample.evaluate(()=>navigator.clipboard.readText()),/app\.py:18-19$/);
      await sample.evaluate(()=>getSelection().removeAllRanges());
      const yaml=sample.locator('#files details[data-path="config.yaml"]');
      await yaml.locator("summary b").click();
      await yaml.locator(".tok-keyword").waitFor();
      assert.deepEqual(await yaml.locator(".tok-key").allTextContents(),["settings","enabled","limit"]);
      assert.equal(await yaml.locator(".tok-number").innerText(),"8");
      return {sample,added};
    }
    textOnly=true;
    await checkColors();
    textOnly=false;
    const {sample,added}=await checkColors();
    const originalNode=await added.elementHandle(), count=loads.length;
    const height=()=>added.evaluate(e=>e.getBoundingClientRect().height);
    const initialHeight=await height();
    assert.equal(await sample.locator("#zoomReset").innerText(),"90%");
    await sample.click("#zoomOut");
    assert.ok(await height()<initialHeight);
    await sample.click("#zoomOut");
    assert.ok(await sample.locator("#zoomOut").isDisabled());
    await sample.click("#zoomReset");
    assert.equal(await sample.locator("#zoomReset").innerText(),"100%");
    assert.ok(await height()>initialHeight);
    for(let i=0;i<5;i++) await sample.click("#zoomIn");
    assert.ok(await sample.locator("#zoomIn").isDisabled());
    assert.equal(await host.evaluate(()=>getComputedStyle(document.body).zoom),"1");
    assert.equal(loads.length,count);
    assert.ok(await originalNode.evaluate(n=>n.isConnected));
    await host.setViewportSize({width:390,height:820});
    await settingTips(sample);
    assert.ok(await sample.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    const reopened=await openPanel(null);
    assert.equal(await reopened.locator("#zoomReset").innerText(),"150%");
    await reopened.click("#zoomReset");
    assert.deepEqual(errors,[]);
  } finally {
    input.close();
    process.stdin.pause();
    await browser.close();
  }
})().catch(error=>{console.error(error.stack.slice(0,650));process.exitCode=1;});
