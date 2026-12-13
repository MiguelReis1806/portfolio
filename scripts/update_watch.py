#!/usr/bin/env python3
"""Collect public RSS metadata and update the static portfolio. No API key."""
import concurrent.futures as cf
import datetime as dt
import email.utils
import html
import json
import re
import sys
import unicodedata
import urllib.parse as up
import urllib.request as ur
import xml.etree.ElementTree as ET
from pathlib import Path
from html.parser import HTMLParser

ROOT=Path(__file__).resolve().parents[1]
PAGE=ROOT/'site/index.html'
MARKER=re.compile(r'(<script id="watch-data" type="application/json">)(.*?)(</script>)', re.S)
DOMAINS={'CNIL':'cnil.fr','ANSSI':'cyber.gouv.fr','Inria':'inria.fr','OpenAI':'openai.com','Anthropic':'anthropic.com','Parlement européen':'europarl.europa.eu','Le Monde':'lemonde.fr'}

def google(query):
    return 'https://news.google.com/rss/search?'+up.urlencode({'q':query+' when:30d','hl':'fr','gl':'FR','ceid':'FR:fr'})
FEEDS={'Google Actualités':google('"intelligence artificielle" (risques OR innovation OR emploi OR réglementation)'),**{name:google('("intelligence artificielle" OR "artificial intelligence" OR "AI Act") site:'+domain) for name,domain in DOMAINS.items()},'OpenAI RSS':'https://openai.com/news/rss.xml'}
class Plain(HTMLParser):
    def __init__(self): super().__init__(convert_charrefs=True); self.parts=[]
    def handle_data(self,data): self.parts.append(data)
def clean(value):
    p=Plain(); p.feed(value or ''); return ' '.join(html.unescape(' '.join(p.parts)).split())
def norm(value):
    return ''.join(c for c in unicodedata.normalize('NFKD',value.casefold()) if not unicodedata.combining(c))
def classify(title,summary):
    t=norm(title+' '+summary)
    terms=[('Réglementation',r'\b(ai act|reglement|regulation|loi|legislation|conformite|cnil|parlement)\w*'),('Dangers',r'\b(risque|danger|menace|fraude|deepfake|biais|desinformation|attaque|vulnerabilite|privacy|safety|risk|cybersecurite|security|cryptograph)\w*'),('Opportunités',r'\b(innovation|progres|productivite|recherche|sante|education|automatisation|research|breakthrough|launch|productivity|improve|medical)\w*')]
    return next((cat for cat,rx in terms if re.search(rx,t)),'Autres')
def parse_date(s):
    try: d=email.utils.parsedate_to_datetime(s)
    except (ValueError,TypeError):
        try: d=dt.datetime.fromisoformat(s.replace('Z','+00:00'))
        except (ValueError,AttributeError): return None
    if d.tzinfo is None: d=d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc).date().isoformat()
def safe_url(url):
    try: u=up.urlsplit(url); return u.scheme in ('http','https') and bool(u.hostname) and not u.username and not u.password
    except ValueError: return False
def parse_feed(raw,name,today):
    root=ET.fromstring(raw); rows=[]
    atom='{http://www.w3.org/2005/Atom}'
    rss=root.findall('.//item'); entries=rss or root.findall('.//'+atom+'entry')
    for e in entries:
        if rss:
            title=clean(e.findtext('title')); url=(e.findtext('link') or '').strip(); source=clean(e.findtext('source')) or name; date=parse_date(e.findtext('pubDate') or e.findtext('{http://purl.org/dc/elements/1.1/}date') or ''); summary=clean(e.findtext('description'))
        else:
            title=clean(e.findtext(atom+'title')); link=next((x for x in e.findall(atom+'link') if x.get('rel','alternate')=='alternate'),None); url=link.get('href','') if link is not None else ''; source=name; date=parse_date(e.findtext(atom+'published') or e.findtext(atom+'updated') or ''); summary=clean(e.findtext(atom+'summary'))
        if title.endswith(' - '+source): title=title[:-len(source)-3]
        if not title or not safe_url(url) or not date or date>today.isoformat() or date<(today-dt.timedelta(days=45)).isoformat(): continue
        # Google RSS usually repeats only title and publisher, not a genuine abstract.
        if up.urlsplit(url).hostname=='news.google.com' or norm(summary).startswith(norm(title)): summary=''
        if summary: summary=summary[:180].rsplit(' ',1)[0]+'…' if len(summary)>180 else summary
        if name=='OpenAI RSS': source='OpenAI'
        rows.append(dict(title=title[:350],url=url,source=source[:120],date=date,category=classify(title,summary),summary=summary))
    return rows[:40]
def fetch(name,url,today):
    req=ur.Request(url,headers={'User-Agent':'Portfolio-BTS-SIO RSS reader/1.0','Accept':'application/rss+xml,application/atom+xml,application/xml,text/xml'})
    with ur.urlopen(req,timeout=18) as res:
        raw=res.read(4_000_001)
    if len(raw)>4_000_000: raise ValueError('Flux trop volumineux')
    return parse_feed(raw,name,today)
def merge(old,new):
    # Keep existing curated direct links and summaries, then add new items.
    result=[]; titles=set(); urls=set()
    for item in list(old)+list(new):
        key=re.sub(r'[^a-z0-9]+',' ',norm(item['title'])).strip(); url=item['url'].split('#')[0]
        if not key or key in titles or url in urls: continue
        titles.add(key);urls.add(url);result.append(item)
    return sorted(result,key=lambda x:x['date'],reverse=True)[:300]
def run():
    page=PAGE.read_text(); match=MARKER.search(page)
    if not match: raise RuntimeError('Bloc watch-data introuvable')
    old=json.loads(match[2]); today=dt.datetime.now(dt.timezone.utc).date(); found=[]; ok=0
    with cf.ThreadPoolExecutor(max_workers=5) as pool:
        jobs={pool.submit(fetch,n,u,today):n for n,u in FEEDS.items()}
        for job in cf.as_completed(jobs):
            try:
                rows=job.result();found.extend(rows);ok+=1;print(jobs[job],len(rows),'articles')
            except Exception as exc: print(jobs[job], 'échec:',type(exc).__name__,file=sys.stderr)
    if not ok: raise RuntimeError('Tous les flux ont échoué ; historique conservé.')
    updated={'updated_at':dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds'),'feeds_ok':ok,'feeds_total':len(FEEDS),'articles':merge(old['articles'],found)}
    data=json.dumps(updated,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c')
    content=page[:match.start(2)]+data+page[match.end(2):]; temp=PAGE.with_suffix('.tmp');temp.write_text(content);temp.replace(PAGE)
    print(len(updated['articles']),'articles conservés')
if __name__=='__main__': run()
