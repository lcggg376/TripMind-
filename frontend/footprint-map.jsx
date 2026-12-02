// Labels are laid out in screen pixels so a city name stays readable at every viewport size.
const footprintReferenceCities = ["110000", "310000", "510100", "610100", "650100", "420100", "230100", "540100"];
function footprintCityName(name) {
  return name.replace(/特别行政区$|市$/, "")
    .replace(/(朝鲜族|土家族|黎族|藏族|彝族|布依族|苗族|哈尼族|壮族|傣族|白族|傈僳族|回族|蒙古|柯尔克孜|哈萨克).*自治[州县]$/, "");
}

function footprintViewport(frame, x, y, width, height) {
  const scale = Math.min(width / frame[2], height / frame[3]);
  const dx = x + (width - frame[2] * scale) / 2 - frame[0] * scale;
  const dy = y + (height - frame[3] * scale) / 2 - frame[1] * scale;
  return {transform: "translate(" + dx + " " + dy + ") scale(" + scale + ")",
    point: ([lng, lat]) => [dx + lng * scale, dy + lat * scale]};
}

function footprintLabels(pins, width, height, inset) {
  const compact = width < 580;
  const labels = [];
  const occupied = inset ? [inset] : [];
  const overlaps = (a,b) => a.x < b.x+b.w && b.x < a.x+a.w && a.y < b.y+b.h && b.y < a.y+a.h;
  const dots = pins.map(p => ({x:p.x-3, y:p.y-3, w:6, h:6}));
  for (const p of pins) {
    if (p.inset && !p.lit && !p.selected) continue;
    const font = p.lit || p.selected ? (compact ? 13 : 16) : (compact ? 11 : 13);
    const name = footprintCityName(p.name);
    const w = name.length * font + 5;
    const offsets = [[9,0],[-9,0],[12,-15],[-12,-15],[12,15],[-12,15],
                     [22,-28],[-22,-28],[22,28],[-22,28],[10,-42],[-10,42]];
    // Give adjacent lights separate callouts, on the outside of each pair.
    if (p.lit) {
      let nearby = null, nearest = 34;
      for (const q of pins) {
        if (!q.lit || q === p) continue;
        const distance = Math.hypot(q.x-p.x, q.y-p.y);
        if (distance < nearest) { nearby = q; nearest = distance; }
      }
      if (nearby) {
        const dx = p.x < nearby.x ? -1 : 1;
        const dy = p.y < nearby.y ? -1 : 1;
        offsets.unshift([28*dx,19*dy],[28*dx,-19*dy]);
      }
      if (p.inset) offsets.unshift([inset.x-p.x-7,0]);
    }
    for (const [dx, dy] of offsets) {
      const x = p.x + dx - (dx < 0 ? w : 0);
      const y = p.y + dy;
      const box = {x:x-2,y:y-font/2-3,w:w+4,h:font+6};
      if (box.x < 2 || box.x+box.w > width-2 || box.y < 2 || box.y+box.h > height-2 ||
          occupied.some(b => overlaps(b,box)) || dots.some(b => overlaps(b,box))) continue;
      occupied.push(box);
      labels.push({...p, name, tx:dx < 0 ? x+w : x, ty:y, left:dx < 0, leader:dy !== 0, font});
      break;
    }
  }
  return labels;
}

function FootprintMap({province, catalog, marks, selected, flash, onProvince, onCity}) {
  const layer = province || "national";
  const [attempt, setAttempt] = React.useState(0);
  const [result, setResult] = React.useState(null);
  const host = React.useRef(null);
  const [size, setSize] = React.useState([0, 0]);
  const mapId = React.useId().replace(/:/g, "");
  React.useLayoutEffect(() => {
    const el = host.current;
    const measure = () => setSize(previous => {
      const w = el.clientWidth, h = el.clientHeight;
      return previous[0] === w && previous[1] === h ? previous : [w,h];
    });
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  React.useEffect(() => {
    const controller = new AbortController();
    readFootprintAsset(layer, controller.signal).then(paths => {
      if (!controller.signal.aborted) setResult({layer, paths});
    }).catch(() => { if (!controller.signal.aborted) setResult({layer, failed: true}); });
    return () => controller.abort();
  }, [layer, attempt]);

  const [width,height] = size;
  const frames = catalog.frames[layer];
  const frame = frames.main;
  const pad = width < 600 ? 10 : 24;
  const camera = footprintViewport(frame,pad,pad,Math.max(1,width-2*pad),Math.max(1,height-2*pad));
  const iw = Math.max(44,Math.min(width * .105,height * .19,102)), ih = iw * 1.2;
  const inset = frames.inset && {x:width-iw-pad,y:height-ih-pad-14,w:iw,h:ih+16};
  const mini = inset && footprintViewport(frames.inset,inset.x,inset.y,iw,ih);
  const cityIds = new Set(marks.city_ids);
  const litAreas = province ? cityIds : new Set(marks.province_ids);
  const pins = Object.entries(catalog.cities)
    .filter(([id,city]) => province ? city.province === province : cityIds.has(id) || footprintReferenceCities.includes(id))
    .map(([id,city]) => {
      const point = province ? city.local : city.national;
      const inInset = Boolean(inset && point[1] > frame[1]+frame[3]);
      const [x,y] = (inInset ? mini : camera).point(point);
      return {id,name:city.name,x,y,lit:cityIds.has(id),selected:selected === id,inset:inInset};
    }).sort((a,b) => Number(b.selected)-Number(a.selected) || Number(b.lit)-Number(a.lit));
  const labels = footprintLabels(pins,width,height,inset);
  const activate = (e,fn) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fn(); } };
  const action = id => province ? onCity(id) : onProvince(id);
  const waiting = result?.layer !== layer;
  return <div className="fp-map-stage" ref={host}>
    {waiting ? <div className="fp-placeholder" role="status">正在载入地图…</div>
    : result.failed ? <div className="fp-placeholder" role="alert">边界暂时无法加载<button onClick={() => {setResult(null); setAttempt(n => n+1);}}>重试地图</button></div>
    : width > 0 && height > 0 && <svg className="fp-map" viewBox={["0 0",width,height].join(" ")} role="group"
        aria-label={province ? catalog.provinces[province]+"城市地图" : "全国足迹地图"}>
      <defs>
        <radialGradient id={mapId+"halo"}><stop stopColor="#fff1b6" stopOpacity=".94"/><stop offset=".22" stopColor="#ffc367" stopOpacity=".73"/><stop offset=".56" stopColor="#edaa4b" stopOpacity=".27"/><stop offset="1" stopColor="#edaa4b" stopOpacity="0"/></radialGradient>
        <linearGradient id={mapId+"gold"} x2=".85" y2="1"><stop stopColor="#b49156"/><stop offset="1" stopColor="#82603a"/></linearGradient>
        <clipPath id={mapId+"main"}><rect x={frame[0]} y={frame[1]} width={frame[2]} height={frame[3]}/></clipPath>
      </defs>
      <g transform={camera.transform}><g clipPath={"url(#"+mapId+"main)"}>
        <g id={mapId+"shapes"}>{Object.entries(result.paths).map(([id,path]) => {
          const name = province ? catalog.cities[id].name : catalog.provinces[id];
          return <path key={id} d={path} fillRule="evenodd" className="fp-region" data-lit={litAreas.has(id)}
            data-selected={selected === id} fill={litAreas.has(id) ? "url(#"+mapId+"gold)" : "#293b3b"}
            aria-label={name} role="button" tabIndex="0" onClick={() => action(id)} onKeyDown={e => activate(e,() => action(id))}>
            <title>{name} · {litAreas.has(id) ? "已点亮" : "未点亮"}</title></path>;
        })}</g>
      </g></g>
      {inset && <g aria-hidden="true" pointerEvents="none">
        <rect className="fp-inset-bg" x={inset.x} y={inset.y} width={iw} height={ih}/>
        <svg x={inset.x} y={inset.y} width={iw} height={ih} viewBox={frames.inset.join(" ")}><use href={"#"+mapId+"shapes"} /></svg>
        <text className="fp-inset-label" x={inset.x+2} y={inset.y+ih+13}>南海诸岛</text>
      </g>}
      {pins.slice().reverse().map(p => <g key={p.id} transform={"translate("+p.x+" "+p.y+")"} className="fp-pin" data-city={p.id} data-lit={p.lit}
        aria-hidden="true" onClick={() => onCity(p.id)}><title>{p.name}</title>
        <circle r="7" fill="transparent"/>
        {p.lit && <><circle r="15" fill={"url(#"+mapId+"halo)"}/><circle r="5.7" className="fp-pin-ring"/></>}
        {p.selected && <circle r="9" className="fp-pin-ring"/>}
        <circle r={p.lit ? 3.1 : 1.9} fill={p.lit ? "#fff5c6" : "#a2afa5"}/>
        {flash === p.id && p.lit && <circle className="fp-ripple" r="5"/>}
      </g>)}
      {labels.map(p => <g className="fp-place-label" data-lit={p.lit || p.selected} key={p.id}
        aria-hidden="true" onClick={() => onCity(p.id)}>
        {p.leader && <path d={"M"+p.x+" "+p.y+" L"+(p.tx+(p.left ? 11 : -11))+" "+p.ty+" h"+(p.left ? -7 : 7)}/>}
        <text x={p.tx} y={p.ty} dominantBaseline="central" textAnchor={p.left ? "end" : "start"} fontSize={p.font}>{p.name}</text>
      </g>)}
    </svg>}
  </div>;
}

window.FootprintMap = FootprintMap;
