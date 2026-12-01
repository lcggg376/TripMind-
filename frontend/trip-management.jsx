const tripManagementCategories = [
  ["itinerary", "完整行程"], ["places", "地点"], ["transport", "交通"],
  ["lodging", "住宿"], ["dining", "餐饮"], ["reservations", "预订"],
  ["expenses", "费用"], ["packing", "行李清单"],
];

function TripManagement({ plan, planId, dayIdx, section, onSection, onSaved, onLodging, onEdit }) {
  const [editing, setEditing] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState("");
  const raw = plan._raw || {};
  const list = raw.management?.[section] || [];
  const dayNumber = raw.days?.[dayIdx]?.day || dayIdx + 1;
  const rows = section === "packing" ? list : list.filter(item => item.day == null || item.day === dayNumber);
  const item = editing || {};
  React.useEffect(() => { setEditing(null); setError(""); }, [section, dayIdx, planId]);

  const save = async entries => {
    setBusy(true); setError("");
    try {
      const response = await apiJson(`/api/plan/${encodeURIComponent(planId)}/management/${section}`, {
        method: "PUT", body: JSON.stringify({ items: entries }),
      });
      onSaved(response.plan);
      setEditing(null);
    } catch (err) { setError(err.message || "保存失败，请重试"); }
    finally { setBusy(false); }
  };
  const submit = event => {
    event.preventDefault();
    const record = { id: item.id || (crypto.randomUUID?.() || String(Date.now())), title: item.title.trim(),
      detail: item.detail || "", amount: item.amount || "", packed: !!item.packed,
      day: section === "packing" ? null : dayNumber };
    if (!record.title) return;
    save(item.id ? list.map(row => row.id === item.id ? record : row) : [...list, record]);
  };
  const day = raw.days?.[dayIdx] || {};
  const timeline = day.timeline || [];
  const actual = section === "places" ? timeline.filter(row => row.type === "attraction")
    : section === "dining" ? timeline.filter(row => ["lunch", "dinner", "breakfast", "meal"].includes(row.type))
    : [];
  return <section className="trip-management">
    <nav className="trip-management-tabs" aria-label="行程管理分类">
      {tripManagementCategories.map(([key, label]) => <button key={key} aria-pressed={section === key}
        onClick={() => onSection(key)}>{label}</button>)}
    </nav>
    {section === "itinerary" ? <div className="trip-management-summary">
      {raw.hotel && <section><h4>住宿</h4><p>{raw.hotel}</p></section>}
      {["places", "transport", "dining", "reservations", "expenses", "packing"].map(key => {
        const items = (raw.management?.[key] || []).filter(row => key === "packing" || row.day == null || row.day === dayNumber);
        return items.length ? <section key={key}><h4>{tripManagementCategories.find(c => c[0] === key)[1]}</h4>
          {items.map(row => <p key={row.id}>{key === "packing" && (row.packed ? "☑ " : "☐ ")}{row.title}
            {row.amount && ` · ¥${row.amount}`}{row.detail && ` · ${row.detail}`}</p>)}</section> : null;
      })}
    </div> : section === "lodging" ? <div className="trip-management-card"><h3>住宿</h3>
      <p>{raw.hotel || "暂未填写住宿"}</p><button onClick={onLodging}>编辑住宿与位置</button></div> :
      <div className="trip-management-card">
        <header><h3>{tripManagementCategories.find(c => c[0] === section)?.[1]}</h3>
          <button onClick={() => setEditing({ title: "", detail: "", amount: "" })}>添加</button></header>
        {actual.length > 0 && <><h4>当天安排</h4>{actual.map((row, i) => <p key={i}>
          {row.start_time && `${row.start_time} `}{row.name}</p>)}<button onClick={onEdit}>编辑当天安排</button></>}
        {section === "transport" && (day.transport_legs || []).map((leg, i) => <p key={i}>
          {leg.from_name} → {leg.to_name} · {leg.duration_minutes == null ? "待查询" : `约 ${leg.duration_minutes} 分钟`}</p>)}
        {rows.length === 0 && !actual.length && !(section === "transport" && day.transport_legs?.length) && <p>暂未添加</p>}
        {rows.map(row => <article key={row.id}>
          {section === "packing" && <input type="checkbox" aria-label={`已准备 ${row.title}`} checked={row.packed}
            onChange={event => save(list.map(entry => entry.id === row.id ? {...entry, packed: event.target.checked} : entry))} />}
          <div><strong>{row.title}</strong>{row.amount && <span> · ¥{row.amount}</span>}{row.detail && <p>{row.detail}</p>}</div>
          <button onClick={() => setEditing({...row})}>编辑</button><button disabled={busy} onClick={() => save(list.filter(entry => entry.id !== row.id))}>删除</button>
        </article>)}
        {editing && <form onSubmit={submit}>
          <label>名称<input required maxLength="200" value={item.title || ""} onChange={event => setEditing({...item, title: event.target.value})}/></label>
          {section === "expenses" && <label>金额（元）<input maxLength="80" value={item.amount || ""} onChange={event => setEditing({...item, amount: event.target.value})}/></label>}
          <label>备注<textarea maxLength="2000" value={item.detail || ""} onChange={event => setEditing({...item, detail: event.target.value})}/></label>
          <button disabled={busy} type="submit">{busy ? "保存中…" : "保存"}</button>
          <button type="button" disabled={busy} onClick={() => setEditing(null)}>取消</button>
        </form>}
      </div>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
