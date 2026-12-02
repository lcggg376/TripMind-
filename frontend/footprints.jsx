const footprintAssets = "/assets/footprints/";

async function readFootprintAsset(name, signal) {
  const response = await fetch(footprintAssets + name + ".json", {signal});
  if (!response.ok) throw new Error("地图数据加载失败");
  return response.json();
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
  const [sheetOpen, setSheetOpen] = React.useState(false);
  const [flash, setFlash] = React.useState("");
  const heading = React.useRef(null);
  const search = React.useRef(null);
  React.useEffect(() => { heading.current?.focus({preventScroll:true}); }, []);
  React.useEffect(() => {
    const controller = new AbortController();
    setError("");
    Promise.all([readFootprintAsset("catalog", controller.signal),
      apiJson("/api/footprints", {signal: controller.signal})])
      .then(([data, saved]) => { if (!controller.signal.aborted) { setCatalog(data); setMarks(saved); } })
      .catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [attempt]);

  function openProvince(id) {
    setProvince(id); setSelected(""); setQuery(""); setFlash(""); setSheetOpen(false);
  }
  function openCity(id) {
    setProvince(catalog.cities[id].province); setSelected(id); setQuery(""); setFlash(""); setSheetOpen(false);
    search.current?.blur();
  }
  async function toggleCity(id) {
    if (saving) return;
    setSaving(true); setError("");
    try {
      const method = marks.city_ids.includes(id) ? "DELETE" : "PUT";
      const saved = await apiJson("/api/footprints/" + encodeURIComponent(id), {method});
      setMarks(saved); setFlash(method === "PUT" ? id : "");
    } catch (e) { setError(e.message); }
    finally { setSaving(false); }
  }
  const ready = Boolean(catalog && marks);
  const term = query.trim().toLowerCase();
  const lit = new Set(marks?.city_ids || []);
  const matches = ready ? Object.entries(catalog.cities).filter(([id,city]) => {
    if (!term) return province ? city.province === province : lit.has(id);
    return [city.name,catalog.provinces[city.province],...city.aliases].some(name => name.toLowerCase().includes(term));
  }) : [];
  const city = catalog?.cities[selected];
  const listTitle = term ? "搜索结果" : province ? "省内城市" : "已点亮的城市";
  return <section className="fp-atlas">
    <header className="fp-topbar">
      <nav aria-label="足迹导航"><button className="fp-back" onClick={onBack} aria-label="返回旅行画像"><span aria-hidden="true">‹</span>旅行画像</button>
        <span className="fp-crumb">旅行足迹</span></nav>
      <label className="fp-search"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.4"/><path d="m15.5 15.5 4.5 4.5"/></svg>
        <input ref={search} type="search" aria-label="查找城市" placeholder="查找城市或省份" value={query} disabled={!ready}
          onFocus={() => setSheetOpen(true)} onChange={e => { setQuery(e.target.value); setSelected(""); setSheetOpen(true); }}/>
      </label>
    </header>
    {error && <div className="fp-error" role="alert">{error} {!ready && <button onClick={() => setAttempt(a=>a+1)}>重新载入</button>}</div>}
    <div className="fp-layout">
      <header className="fp-header"><h1 ref={heading} tabIndex="-1">旅行足迹</h1>
        {ready && <div className="fp-counts" aria-live="polite">
          <span><b>{marks.province_ids.length}</b>个省级地区</span>
          <span><b>{marks.city_ids.length}</b>座城市</span>
          <span><b>{marks.recorded_trip_count}</b>次旅行</span>
        </div>}
      </header>
      <section className="fp-canvas" aria-label="足迹地图">
        {ready ? <><div className="fp-maphead">
          <div className="fp-map-select"><select aria-label="浏览省级地区" value={province} onChange={e=>openProvince(e.target.value)}>
            <option value="">全国</option>{Object.entries(catalog.provinces).map(([id,name])=><option key={id} value={id}>{name}</option>)}
          </select><UiIcon name="chevron-down" size={14}/></div>
          {province && <button className="fp-reset" onClick={()=>openProvince("")}>返回全国</button>}
        </div>
        <FootprintMap province={province} catalog={catalog} marks={marks} selected={selected} flash={flash} onCity={openCity} onProvince={openProvince}/></>
        : !error && <div className="fp-placeholder" role="status">正在读取足迹…</div>}
      </section>
      {ready && <aside className="fp-panel" data-expanded={sheetOpen}>
        {city && <div className="fp-city"><div><strong>{city.name}</strong><small>{catalog.provinces[province]} · {lit.has(selected) ? "已点亮" : "未点亮"}</small></div>
          <button className={lit.has(selected) ? "fp-revoke" : "fp-action"} disabled={saving} onClick={()=>toggleCity(selected)}>
            {saving ? "正在保存…" : lit.has(selected) ? "撤销点亮" : "点亮城市"}</button></div>}
        <div className="fp-list-head"><h2>{listTitle}</h2><span>{matches.length}</span></div>
        <button className="fp-sheet-toggle" aria-expanded={sheetOpen} aria-controls="fp-city-index" onClick={()=>setSheetOpen(v=>!v)}>
          <strong>{listTitle}</strong><span>{matches.length}</span><UiIcon name={sheetOpen ? "chevron-down" : "chevron-up"} size={17}/></button>
        <div className="fp-list" id="fp-city-index">{matches.map(([id,item])=>
          <button key={id} aria-pressed={selected===id} onClick={()=>openCity(id)} data-lit={lit.has(id)}>
            <span className="fp-list-dot" aria-hidden="true"/><span>{item.name}</span>
            <small>{province ? (lit.has(id) ? "已点亮" : "未点亮") : catalog.provinces[item.province]}</small>
          </button>)}
          {!matches.length && <p>{term ? "没有找到匹配的城市。" : "搜索一座去过的城市，点亮第一处足迹。"}</p>}</div>
      </aside>}
    </div>
    <footer className="fp-footer"><div className="fp-legend"><span>到访城市</span><span>{province ? "已点亮市域" : "已点亮省域"}</span></div>
      <span className="fp-hint">{province ? "选择城市，管理足迹" : "选择省份，查看城市足迹"}</span></footer>
  </section>;
}

Object.assign(window, { FootprintAtlas, readFootprintAsset });
