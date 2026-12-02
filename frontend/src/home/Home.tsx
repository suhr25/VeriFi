import { useEffect, useMemo, useState } from "react";
import { ArrowRight, ArrowUpRight, Building2, ChartNoAxesCombined, CheckCheck, FileText, Layers3, Search, ShieldCheck } from "lucide-react";
import { Brand } from "../components/Brand";
import { publicApi } from "../services/api";
import example from "./annual-example.json";
import "./home.css";

const paths = [
  { name: "Companies", url: "#companies", icon: Building2, copy: "Compare revenue, profit and growth across listed companies." },
  { name: "Industries", url: "#industries", icon: Layers3, copy: "Explore NSE sectors and see how peers perform." },
  { name: "IPOs", url: "#ipo-list", icon: ChartNoAxesCombined, copy: "Review public issues and the filings behind them." },
  { name: "Claim verification", url: "/verify", icon: ShieldCheck, copy: "Check a financial statement against its source." },
];
const crore = (value: number) => (value / 1e7).toLocaleString("en-IN", { maximumFractionDigits: 4 });
const date = (iso: string) => new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });

export function Evidence() {
  const [selected, select] = useState(3);
  const q = example.quarters[selected];
  const check = example.check;
  return <section className="evidence" aria-label="Interactive filing evidence">
    <header><span className="home-label"><Layers3 size={15}/> Evidence trail</span><small>FY 2025/26</small></header>
    <div className="ev-body"><div className="ev-company"><span className="ev-symbol">TCS</span><h2>{example.name}</h2></div>
      <div className="ev-flow"><div className="ev-docs">{example.quarters.map((f,i) =>
        <button key={f.period_end} aria-pressed={i===selected} onClick={()=>select(i)} style={{animationDelay:i*75+"ms"}}><FileText size={15}/><span>Q{i+1} filing<small>{date(f.period_end)}</small></span></button>)}</div>
        <svg viewBox="0 0 50 216" preserveAspectRatio="none" className="ev-lines" aria-hidden="true">{[23,80,136,193].map((y,i)=><path key={i} className={selected===i?"chosen":""} d={`M0 ${y} C28 ${y} 20 108 50 108`} pathLength="1"/>)}</svg>
        <div className="ev-result"><div className="ev-number"><small>Annual revenue</small><strong>₹{crore(check.reported)} <em>Cr</em></strong><span>Year ended 31 Mar 2026</span></div>
        <button className="ev-checked" aria-pressed={selected===4} onClick={()=>select(4)}><CheckCheck size={16}/> {check.status==="verified"?"Annual total verified":"Inspect annual check"}</button></div>
      </div>
      <div className="ev-detail" aria-live="polite">{q ? <><span>Q{selected+1} revenue · ₹{crore(q.revenue)} Cr</span><a href={q.filing_url} target="_blank" rel="noreferrer">Open filing <ArrowUpRight size={14}/></a></> : <span>{check.detail}</span>}</div>
    </div></section>;
}

function CompanySearch({enterWorkspace}:{enterWorkspace:(route:string)=>void}) {
  const [items, setItems] = useState<{name:string;symbol:string}[]>([]);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(-1);
  const [focused, focus] = useState(false);
  const [state, status] = useState("loading");
  const [attempt, retry] = useState(0);
  useEffect(()=>{let valid=true; publicApi.listings().then(list=>{if(valid){setItems(list);status("ready");}}).catch(()=>{if(valid)status("error");});return ()=>{valid=false;};},[attempt]);
  const term=query.trim().toLowerCase();
  const results=useMemo(()=>term ? items.filter(c=>c.symbol.toLowerCase().includes(term)||c.name.toLowerCase().includes(term)).sort((a,b)=>Number(b.symbol.toLowerCase()===term)-Number(a.symbol.toLowerCase()===term)).slice(0,6):[],[items,term]);
  const show=focused && !!term;
  const open=(symbol:string)=>{enterWorkspace("companies/"+encodeURIComponent(symbol));};
  return <div className="home-search" onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget))focus(false);}}>
    <Search size={20}/><input role="combobox" aria-label="Search company or NSE symbol" aria-autocomplete="list" aria-expanded={show} aria-controls="company-options" aria-activedescendant={show && active>=0?"listing-"+active:undefined} placeholder="Search company or NSE symbol" value={query} onFocus={()=>focus(true)} onChange={e=>{setQuery(e.target.value);setActive(-1);focus(true);}} onKeyDown={e=>{
      if(e.key==="Escape"){focus(false);return;}
      if(!results.length)return;
      if(e.key==="ArrowDown"||e.key==="ArrowUp"){e.preventDefault();focus(true);setActive(i=>e.key==="ArrowDown"?(i+1)%results.length:(i<=0?results.length-1:i-1));}
      if(e.key==="Enter" && show) open(results[Math.max(active,0)].symbol);
    }}/><kbd>↵</kbd>
    {show && <div className="home-options"><div role="listbox" id="company-options" aria-label="Matching companies">{results.map((c,i)=><button type="button" role="option" id={"listing-"+i} key={c.symbol} aria-selected={active===i} onClick={()=>open(c.symbol)}><b>{c.symbol}</b>{c.name}</button>)}</div>
    {!results.length && <p role="status">{state==="loading"?"Loading NSE listings…":state==="error"?"Listings could not be loaded.":"No matching companies. Try another name or symbol."} {state==="error" && <button onClick={()=>{status("loading");retry(n=>n+1);}}>Retry</button>}</p>}</div>}
  </div>;
}

export default function Home({signedIn,enterWorkspace}:{signedIn:boolean;enterWorkspace:(route:string)=>void}) {
  return <div className="vf-home" onClick={event=>{
    const anchor=(event.target as Element).closest("a");
    const href=anchor?.getAttribute("href");
    if(href?.startsWith("#") && !["#signin","#home"].includes(href) && !event.ctrlKey && !event.metaKey && !event.shiftKey){
      event.preventDefault(); enterWorkspace(href.slice(1));
    }
  }}><header className="home-header"><a href="#home" aria-label="VeriFi home"><Brand tagline={false} size={32}/></a>
    <nav aria-label="Research destinations">{paths.slice(0,3).map(p=><a key={p.url} href={p.url}>{p.name}</a>)}</nav><a className="home-sign" href={signedIn?"#companies":"#signin"}>{signedIn?"Workspace":"Sign in"} <ArrowUpRight size={15}/></a></header>
    <main><section className="home-hero"><div className="home-intro"><span className="home-label"><span className="index-mark"/> Indian equity research</span><h1>Company financials,<br/><em>checked against<br/> the filings.</em></h1>
      <p>Explore Indian companies, compare performance and trace each figure back to published results.</p><CompanySearch enterWorkspace={enterWorkspace}/>
      <div className="home-actions"><a href="#companies">Explore companies <ArrowRight size={15}/></a><a href="/verify"><ShieldCheck size={15}/> Verify a claim</a></div>
    </div><Evidence/></section>
    <section className="home-explore"><h2>Research workspace</h2><div>{paths.map(({name,url,icon:Icon,copy})=><a key={url} href={url}><Icon size={22}/><ArrowUpRight size={16}/><h3>{name}</h3><p>{copy}</p></a>)}</div></section></main></div>;
}
