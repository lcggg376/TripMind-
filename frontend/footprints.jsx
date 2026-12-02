const footprintAssets = "/assets/footprints/";

async function readFootprintAsset(name, signal) {
  const response = await fetch(footprintAssets + name + ".json", {signal});
  if (!response.ok) throw new Error("地图数据加载失败");
  return response.json();
}

function FootprintMap({province, catalog, marks, selected, onPick}) {
  const layer = province || "national";
  const [attempt, setAttempt] = React.useState(0);
  const [result, setResult] = React.useState(null);
  React.useEffect(() => {
    const controller = new AbortController();
    setResult(null);
    readFootprintAsset(layer, controller.signal)
      .then(paths => setResult({layer, paths}))
      .catch(() => { if (!controller.signal.aborted) setResult({layer, failed: true}); });
    return () => controller.abort();
  }, [layer, attempt]);
  if (result?.layer !== layer) return <div className="fp-placeholder" role="status">正在载入地图…</div>;
  if (result.failed) return <div className="fp-placeholder" role="alert">边界暂时无法加载<button onClick={() => setAttempt(attempt + 1)}>重试地图</button></div>;
  const lit = new Set(province ? marks.city_ids : marks.province_ids);
  return <svg className="fp-map" viewBox="0 0 1000 660" role="group" aria-label={province ? catalog.provinces[province] + "城市地图" : "全国足迹地图"}>
    {Object.entries(result.paths).map(([id, path]) => {
      const name = province ? catalog.cities[id].name : catalog.provinces[id];
      return <path key={id} d={path} fillRule="evenodd" className={selected === id ? "fp-selected" : ""}
        data-lit={lit.has(id)} aria-label={name} role="button" tabIndex="0"
        onClick={() => onPick(id)} onKeyDown={event => {
          if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onPick(id); }
        }}><title>{name} · {lit.has(id) ? "已点亮" : "未点亮"}</title></path>;
    })}
  </svg>;
}

function FootprintAtlas({onBack}) {
  const [catalog, setCatalog] = React.useState(null);
  const [marks, setMarks] = React.useState(null);
  const [province, setProvince] = React.useState("");
  const [selected, setSelected] = React.useState("");
  const [query, setQuery] = React.useState("");
  const [error, setError] = React.useState("");
  const [attempt, setAttempt] = React.useState(0);
  const [saving, setSaving] = React.useState(false);
  const heading = React.useRef(null);
  React.useEffect(() => { heading.current?.focus(); }, []);
  React.useEffect(() => {
    const controller = new AbortController();
    setError("");
    Promise.all([readFootprintAsset("catalog", controller.signal),
      apiJson("/api/footprints", {signal: controller.signal})])
      .then(([data, saved]) => { setCatalog(data); setMarks(saved); })
      .catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [attempt]);

  function openProvince(id) {
    setProvince(id); setSelected(""); setQuery("");
  }
  function openCity(id) {
    setProvince(catalog.cities[id].province); setSelected(id); setQuery("");
  }
  async function toggleCity(id) {
    if (saving) return;
    setSaving(true); setError("");
    try {
      const method = marks.city_ids.includes(id) ? "DELETE" : "PUT";
      setMarks(await apiJson("/api/footprints/" + encodeURIComponent(id), {method}));
    } catch (e) { setError(e.message); }
    finally { setSaving(false); }
  }
  const term = query.trim().toLowerCase();
  const ready = catalog && marks;
  const matches = ready ? Object.entries(catalog.cities).filter(([id, city]) => {
    if (!term) return province ? city.province === province : marks.city_ids.includes(id);
    return [city.name, catalog.provinces[city.province], ...city.aliases].some(value => value.toLowerCase().includes(term));
  }) : [];
  const city = catalog?.cities[selected];
  const isLit = marks?.city_ids.includes(selected);
  return <section className="fp-atlas">
    <button className="fp-back" onClick={onBack}>‹ 返回旅行画像</button>
    <header className="fp-header"><h1 ref={heading} tabIndex="-1">旅行足迹</h1>
      {ready && <div className="fp-counts" aria-live="polite"><span><b>{marks.province_ids.length}</b> 个省级地区</span><span><b>{marks.city_ids.length}</b> 座城市</span><span><b>{marks.recorded_trip_count}</b> 次旅行</span></div>}
    </header>
    {error && <div className="fp-error" role="alert">{error} {!ready && <button onClick={() => setAttempt(attempt+1)}>重新载入</button>}</div>}
    {!ready && !error && <p role="status">正在读取足迹…</p>}
    {ready && <div className="fp-layout">
      <div className="fp-canvas">
        <div className="fp-maphead"><h2>{catalog.provinces[province] || "全国"}</h2>
          {province && <button onClick={() => openProvince("")}>返回全国</button>}</div>
        <FootprintMap province={province} catalog={catalog} marks={marks} selected={selected} onPick={province ? openCity : openProvince}/>
        <div className="fp-legend"><span>已点亮</span><span>未点亮</span></div>
      </div>
      <aside className="fp-panel">
        <label>查找城市<input type="search" placeholder="输入城市或省份" value={query} onChange={e => {setQuery(e.target.value); setSelected("");}} /></label>
        <select aria-label="浏览省级地区" value={province} onChange={e => openProvince(e.target.value)}>
          <option value="">全国</option>{Object.entries(catalog.provinces).map(([id,name]) => <option key={id} value={id}>{name}</option>)}
        </select>
        {city && <div className="fp-city"><strong>{city.name}</strong>
          <span>{isLit ? "已单独点亮" : "未点亮"}</span>
          <button className="fp-action" disabled={saving} onClick={() => toggleCity(selected)}>{saving ? "正在保存…" : isLit ? "撤销点亮" : "点亮城市"}</button></div>}
        <h3>{term ? "搜索结果" : province ? "省内城市" : "已点亮的城市"}</h3>
        <div className="fp-list">{matches.map(([id, item]) => <button key={id} aria-pressed={selected === id} onClick={() => openCity(id)}>
          <span>{item.name}<small>{catalog.provinces[item.province]}</small></span>
          <span className="fp-status">{marks.city_ids.includes(id) ? "已点亮" : "选择"}</span>
        </button>)}</div>
        {!matches.length && <p>{term ? "没有找到匹配的城市。" : "搜索一座去过的城市，点亮第一处足迹。"}</p>}
      </aside>
    </div>}
  </section>;
}

window.FootprintAtlas = FootprintAtlas;
