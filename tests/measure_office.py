"""Optional Chrome benchmark. Run explicitly with pytest -q -s tests/measure_office.py."""

from test_office import Office

pytest_plugins = ["test_adaptive_ui"]


def test_measure(studio, browser):
    _, url = studio
    o = Office(browser, url)
    o.open()
    o.until("blits>2")
    # Record office drawing time between first room blit and final canvas blit.
    o.js("""window.renderTimes=[];
    window.originTime=0;
    const blit = CanvasRenderingContext2D.prototype.drawImage;
    CanvasRenderingContext2D.prototype.drawImage=function(source,...args) {
      if (!this.canvas.id && this.canvas.width===384 && source.width===384 && source.height===240 && args.length===2) originTime=performance.now();
      const result=blit.call(this,source,...args);
      if(this.canvas.id==='officeCanvas' && originTime) {renderTimes.push(performance.now()-originTime); originTime=0;}
      return result;
    }""")
    print("Weather, 50th, 95th and maximum draw time in ms (60 frames each)")
    for mode in ("day", "night", "rain"):
        o.js(
            f"""$('officeWeather').value='{mode}';$('officeWeather').dispatchEvent(new Event('change'));window.renderTimes=[]"""
        )
        o.until("renderTimes.length >= 60")
        print(
            mode,
            o.js(
                """(()=>{const sorted=renderTimes.slice(0,60).sort((a,b)=>a-b);return [sorted[29], sorted[56], sorted[59]]})()"""
            ),
        )
    o.js("CanvasRenderingContext2D.prototype.drawImage=blit")
    print("Retained heap and DOM counts at 0/25/50/75/100 cycles")
    for i in range(5):
        if i:
            o.js(
                """(async()=>{for(let i=0;i<25;i++){await changeView(false);await changeView(true);await new Promise(requestAnimationFrame)}})()"""
            )
        browser("HeapProfiler.collectGarbage")
        print(
            i * 25,
            browser("Runtime.getHeapUsage")["usedSize"],
            browser("Memory.getDOMCounters"),
        )
    assert o.js("sockets===1 && errors.length===0 && posts.length===0")
