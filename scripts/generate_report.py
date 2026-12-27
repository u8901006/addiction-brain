#!/usr/bin/env python3
"""
Generate addiction medicine daily report HTML using NVIDIA NIM Nemotron 3.
Reads papers JSON, analyzes with AI, generates styled HTML.
"""

import json
import sys
import os
import time
import argparse
import re
from html import escape
from datetime import datetime, timezone, timedelta

import httpx

API_BASE = os.environ.get(
    "NVIDIA_API_BASE", "https://integrate.api.nvidia.com/v1"
)
MODEL_NAME = os.environ.get("NVIDIA_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b")

# mistralai/mistral-large-4-1t-a52b was retired by NVIDIA on 2026-12-15
# and now returns HTTP 410 Gone. nemotron-3-ultra answered HTTP 404 on
# 2026-12-26; it is kept as a last resort, so retries on the primary model
# matter most.
FALLBACK_MODELS = ["nvidia/nemotron-3-ultra-550b-a55b"]

SYSTEM_PROMPT = (
    "你是成癮醫學與心理學的文獻分析專家。你的任務是：\n"
    "1. 從給到的文獻資料中，篩選出最具當時臨床意義與研究價值的文章\n"
    "2. 每篇文章必須提供中文摘要、關鍵發現、PICO 分析\n"
    "3. 評估其臨床實用性（高/中/低），不要提出用藥建議\n"
    "4. 生成適合醫療人員閱讀的報告\n\n"
    "輸出格式要求：\n"
    "- 語言：中文（台灣用語）\n"
    "- 專業但易讀\n"
    "- 每篇文章須包含：PMID、一句話總結、PICO分析及臨床實用性；書目由程式帶入\n"
    "- 最後提供今日 TOP 3（最重要/最具影響臨床實用的文章）\n"
    "回傳格式必須是 JSON，不要用 markdown code block 包裹。"
)


def repair_json(text: str) -> str:
    import re

    def _fix_string_escapes(s: str) -> str:
        s = re.sub(r'(?<!\\)\n', '\\n', s)
        s = re.sub(r'(?<!\\)\t', '\\t', s)
        s = re.sub(r'(?<!\\)\r', '\\r', s)
        return s

    text = text.strip()
    if not text:
        return text
    text = _fix_string_escapes(text)
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    text = text.strip()

    depth_b = 0
    depth_sq = 0
    in_str = False
    escape = False
    clean = []
    for ch in text:
        if escape:
            clean.append(ch)
            escape = False
            continue
        if ch == '\\' and in_str:
            clean.append(ch)
            escape = True
            continue
        if ch == '"' and not escape:
            in_str = not in_str
            clean.append(ch)
            continue
        if in_str:
            clean.append(ch)
            continue
        if ch == '{':
            depth_b += 1
        elif ch == '}':
            depth_b -= 1
        elif ch == '[':
            depth_sq += 1
        elif ch == ']':
            depth_sq -= 1
        clean.append(ch)

    text = ''.join(clean)

    last_comma = text.rfind(",")
    last_close = max(text.rfind("}"), text.rfind("]"))
    if last_comma > last_close:
        text = text[:last_comma]

    text = re.sub(r',\s*([}\]])', r'\1', text)

    if in_str:
        text += '"'

    open_b = text.count("{") - text.count("}")
    open_sq = text.count("[") - text.count("]")
    if open_sq > 0:
        text += "]" * open_sq
    if open_b > 0:
        text += "}" * open_b

    return text


def load_papers(input_path: str) -> dict:
    if input_path == "-":
        data = json.load(sys.stdin)
    else:
        with open(input_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    return data


class BibliographyError(ValueError):
    """A model result cannot be reliably joined to its PubMed sources."""


def bind_pubmed_sources(analysis: dict, sources: dict) -> dict:
    """Keep generated analysis separate from authoritative bibliographic fields."""
    if not isinstance(analysis, dict):
        raise BibliographyError("Expected a report object")
    seen = set()
    result = dict(analysis)
    for section in ("top_picks", "all_papers"):
        entries = analysis.get(section)
        if not isinstance(entries, list):
            raise BibliographyError(f"Missing or invalid {section}")
        bound = []
        for entry in entries:
            pmid = entry.get("pmid") if isinstance(entry, dict) else None
            if type(pmid) is int:
                pmid = str(pmid)
            if not isinstance(pmid, str) or pmid not in sources:
                raise BibliographyError("Unknown or missing PMID")
            if pmid in seen:
                # Keep the first card for a PMID and drop repeats, instead of
                # rejecting the whole report over one duplicated card.
                print(f"[WARN] Dropped duplicate card for PMID {pmid}", file=sys.stderr)
                continue
            seen.add(pmid)
            source = sources[pmid]
            card = {k: v for k, v in entry.items() if k != "title_zh"}
            card.update(
                pmid=pmid,
                title_en=source["title"],
                journal=source["journal"],
                url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            )
            if not source["abstract"].strip():
                card["summary"] = "PubMed 未提供摘要，請查閱原文。"
                for field in ("pico", "tags", "clinical_utility", "utility_reason"):
                    card.pop(field, None)
            bound.append(card)
        result[section] = bound
    if not seen:
        raise BibliographyError("Model returned no source-linked cards")
    return result


def analyze_papers(api_key: str, papers_data: dict) -> dict:
    tz_taipei = timezone(timedelta(hours=8))
    date_str = papers_data.get("date", datetime.now(tz_taipei).strftime("%Y-%m-%d"))
    paper_count = papers_data.get("count", 0)
    sources = {}
    for p in papers_data["papers"][:25]:
        pmid = str(p.get("pmid", ""))
        title = p.get("title", "").strip()
        if not re.fullmatch(r"[1-9][0-9]*", pmid) or not title or pmid in sources:
            raise BibliographyError("Invalid or duplicate PubMed source metadata")
        sources[pmid] = {
            "pmid": pmid,
            "title": title,
            "journal": p.get("journal", ""),
            "abstract": p.get("abstract", "")[:2000],
            "keywords": p.get("keywords", [])[:5],
        }
    trimmed_papers = list(sources.values())
    papers_text = json.dumps(
        trimmed_papers, ensure_ascii=False, indent=2
    )

    prompt = f"""以下是 {date_str} 從 PubMed 抓取的最新成癮醫學文獻（共 {paper_count} 篇）。

請進行以下分析，並以 JSON 格式回傳（不要用 markdown code block 包裹）：

{{
  "date": "{date_str}",
  "market_summary": "1-2句話總結今日成癮醫學領域的重要趨勢與亮點",
  "top_picks": [
    {{
      "rank": 1,
      "pmid": "原始文獻的 PMID",
      "summary": "一句話總結（中文，點出核心發現與臨床意義）",
      "pico": {{
        "population": "研究對象",
        "intervention": "介入措施",
        "comparison": "對照組",
        "outcome": "主要結果"
      }},
      "clinical_utility": "高/中/低",
      "utility_reason": "簡短說明為何這樣評分",
      "tags": ["標籤1", "標籤2"],
      "emoji": "合適emoji"
    }}
  ],
  "all_papers": [
    {{
      "pmid": "原始文獻的 PMID",
      "summary": "一句話總結",
      "clinical_utility": "高/中/低",
      "tags": ["標籤1"],
      "emoji": "emoji"
    }}
  ],
  "keywords": ["關鍵詞1", "關鍵詞2"],
  "topic_distribution": {{
    "物質使用": 3,
    "行為成癮": 2
  }}
}}

僅依同一 PMID 的摘要轉述；藥名保留英文通用名。不要推論原文未支持的適應症、因果或療效；摘要缺漏時不要猜測。每個 PMID 只能出現一次，不可輸出未提供的 PMID。

原始文獻資料：
{papers_text}

請挑選出最重要的 TOP 5 篇文章放入 top_picks（按重要性排序），其餘放入 all_papers。
每篇 paper 的 tags 最多3個，請從以下選擇：物質使用、酒精、鴉片類、芬太尼、尼古丁、大麻、興奮劑、ketamine、GHB、etomidate、行為成癮、gambling、gaming、強迫性性行為、窺視癖、戀童癖、偷拍、雙重診斷、心理治療、藥物治療、危害減少、復發預防、神經生物學、公共衛生、青少年、司法精神醫學。
注意：回傳純 JSON，不要用 ```json``` 包裹。回傳內容必須是完整可解析的 JSON，不要截斷。"""

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    payload = {
        "model": MODEL_NAME,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "temperature": 1.0,
        "top_p": 0.95,
        "stream": False,
        "max_tokens": 16384,
    }

    models_to_try = [MODEL_NAME] + FALLBACK_MODELS

    for model in dict.fromkeys(models_to_try):
        payload["model"] = model
        if model.startswith("nvidia/nemotron-"):
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        else:
            payload.pop("chat_template_kwargs", None)
        for attempt in range(3):
            text = ""
            try:
                print(
                    f"[INFO] Trying {model} (attempt {attempt + 1})...", file=sys.stderr
                )
                resp = httpx.post(
                    f"{API_BASE}/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=660,
                )
                if resp.status_code == 429:
                    wait = 30 * (attempt + 1)
                    print(f"[WARN] Rate limited, waiting {wait}s...", file=sys.stderr)
                    time.sleep(wait)
                    continue
                resp.raise_for_status()
                data = resp.json()
                text = data["choices"][0]["message"]["content"].strip()
                finish_reason = data["choices"][0].get("finish_reason", "")
                if text.startswith("```"):
                    text = text.split("\n", 1)[1] if "\n" in text else text[3:]
                    text = text.rstrip("`").strip()

                if finish_reason == "length":
                    print(f"[WARN] Response truncated (finish_reason=length), attempting repair...", file=sys.stderr)
                    text = repair_json(text)

                result = bind_pubmed_sources(json.loads(text), sources)
                result["date"] = date_str
                print(
                    f"[INFO] Analysis complete: {len(result.get('top_picks', []))} top picks, {len(result.get('all_papers', []))} total",
                    file=sys.stderr,
                )
                result["analysis_model"] = model
                return result

            except json.JSONDecodeError as e:
                print(
                    f"[WARN] JSON parse failed on attempt {attempt + 1}: {e}",
                    file=sys.stderr,
                )
                repaired = repair_json(text)
                try:
                    result = bind_pubmed_sources(json.loads(repaired), sources)
                    result["date"] = date_str
                    print(f"[INFO] JSON repaired successfully", file=sys.stderr)
                    result["analysis_model"] = model
                    return result
                except (json.JSONDecodeError, BibliographyError) as e2:
                    print(f"[WARN] Repair also failed: {e2}", file=sys.stderr)
                if attempt < 2:
                    time.sleep(10)
                continue
            except BibliographyError as e:
                print(f"[WARN] Invalid PubMed citations from {model}: {e}", file=sys.stderr)
                continue
            except httpx.HTTPStatusError as e:
                print(
                    f"[ERROR] HTTP {e.response.status_code}: {e.response.text[:200]}",
                    file=sys.stderr,
                )
                if e.response.status_code == 429:
                    wait = 30 * (attempt + 1)
                    time.sleep(wait)
                    continue
                if e.response.status_code >= 500 and attempt < 2:
                    # 502/503/504 from NVIDIA are usually brief upstream
                    # glitches: retry the same model before falling back.
                    wait = 20 * (attempt + 1)
                    print(f"[WARN] {model} server error, retrying in {wait}s...", file=sys.stderr)
                    time.sleep(wait)
                    continue
                break
            except httpx.ReadTimeout:
                print(f"[WARN] {model} timed out on attempt {attempt + 1}", file=sys.stderr)
                continue
            except httpx.ConnectTimeout:
                print(f"[WARN] {model} connect timeout on attempt {attempt + 1}", file=sys.stderr)
                continue
            except httpx.TransportError as e:
                print(f"[WARN] {model} network error on attempt {attempt + 1}: {type(e).__name__}", file=sys.stderr)
                if attempt < 2:
                    time.sleep(20 * (attempt + 1))
                continue
            except Exception as e:
                print(f"[ERROR] {model} failed: {type(e).__name__}: {e}", file=sys.stderr)
                break

    print("[ERROR] All models and attempts failed", file=sys.stderr)
    return None


def generate_html(analysis: dict) -> str:
    date_str = analysis.get(
        "date", datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    )
    date_parts = date_str.split("-")
    if len(date_parts) == 3:
        date_display = (
            f"{date_parts[0]}年{int(date_parts[1])}月{int(date_parts[2])}日"
        )
    else:
        date_display = date_str

    summary = analysis.get("market_summary", "")
    top_picks = analysis.get("top_picks", [])
    all_papers = analysis.get("all_papers", [])
    keywords = analysis.get("keywords", [])
    topic_dist = analysis.get("topic_distribution", {})

    top_picks_html = ""
    for pick in top_picks:
        tags_html = "".join(
            f'<span class="tag">{t}</span>' for t in pick.get("tags", [])
        )
        util = pick.get("clinical_utility", "未評估")
        utility_class = (
            "utility-high"
            if util == "高"
            else ("utility-mid" if util == "中" else "utility-low")
        )
        pico = pick.get("pico", {})
        pico_html = ""
        if pico:
            pico_html = f"""
            <div class="pico-grid">
              <div class="pico-item"><span class="pico-label">P</span><span class="pico-text">{pico.get("population", "-")}</span></div>
              <div class="pico-item"><span class="pico-label">I</span><span class="pico-text">{pico.get("intervention", "-")}</span></div>
              <div class="pico-item"><span class="pico-label">C</span><span class="pico-text">{pico.get("comparison", "-")}</span></div>
              <div class="pico-item"><span class="pico-label">O</span><span class="pico-text">{pico.get("outcome", "-")}</span></div>
            </div>"""

        top_picks_html += f"""
        <div class="news-card featured">
          <div class="card-header">
            <span class="rank-badge">#{pick.get("rank", "")}</span>
            <span class="emoji-icon">{pick.get("emoji", "📄")}</span>
            <span class="{utility_class}">{util}</span>
          </div>
          <h3>{escape(pick["title_en"])}</h3>
          <p class="journal-source">{escape(pick["journal"])}</p>
          <p>{pick.get("summary", "")}</p>
          {pico_html}
          <div class="card-footer">
            {tags_html}
            <a href="{pick.get("url", "#")}" target="_blank">閱讀原文 &rarr;</a>
          </div>
        </div>"""

    all_papers_html = ""
    for paper in all_papers:
        tags_html = "".join(
            f'<span class="tag">{t}</span>' for t in paper.get("tags", [])
        )
        util = paper.get("clinical_utility", "未評估")
        utility_class = (
            "utility-high"
            if util == "高"
            else ("utility-mid" if util == "中" else "utility-low")
        )
        all_papers_html += f"""
        <div class="news-card">
          <div class="card-header-row">
            <span class="emoji-sm">{paper.get("emoji", "📄")}</span>
            <span class="{utility_class} utility-sm">{util}</span>
          </div>
          <h3>{escape(paper["title_en"])}</h3>
          <p class="journal-source">{escape(paper["journal"])}</p>
          <p>{paper.get("summary", "")}</p>
          <div class="card-footer">
            {tags_html}
            <a href="{paper.get("url", "#")}" target="_blank">PubMed &rarr;</a>
          </div>
        </div>"""

    keywords_html = "".join(f'<span class="keyword">{k}</span>' for k in keywords)
    topic_bars_html = ""
    if topic_dist:
        max_count = max(topic_dist.values()) if topic_dist else 1
        for topic, count in topic_dist.items():
            width_pct = int((count / max_count) * 100)
            topic_bars_html += f"""
            <div class="topic-row">
              <span class="topic-name">{topic}</span>
              <div class="topic-bar-bg"><div class="topic-bar" style="width:{width_pct}%"></div></div>
              <span class="topic-count">{count}</span>
            </div>"""

    total_count = len(top_picks) + len(all_papers)

    html = f"""<!DOCTYPE html>
<html lang="zh-TW">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<title>Addiction Brain &middot; 成癮醫學文獻日報 &middot; {date_display}</title>
<meta name="description" content="{date_display} 成癮醫學文獻日報，由 AI 自動彙整 PubMed 最新論文"/>
<style>
  :root {{ --bg: #0f1117; --surface: #1a1d27; --line: #2a2d3a; --text: #e8e6e3; --muted: #9ca3af; --accent: #22d3ee; --accent-soft: rgba(34,211,238,0.12); --accent-warm: #f97316; --card-bg: rgba(26,29,39,0.92); }}
  *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ background: linear-gradient(135deg, #0f1117 0%, #1a1040 50%, #0f1117 100%); color: var(--text); font-family: "Noto Sans TC", "PingFang TC", "Helvetica Neue", Arial, sans-serif; min-height: 100vh; overflow-x: hidden; }}
  .container {{ position: relative; z-index: 1; max-width: 880px; margin: 0 auto; padding: 60px 32px 80px; }}
  header {{ display: flex; align-items: center; gap: 16px; margin-bottom: 52px; animation: fadeDown 0.6s ease both; }}
  .logo {{ width: 48px; height: 48px; border-radius: 14px; background: linear-gradient(135deg, var(--accent), #6366f1); display: flex; align-items: center; justify-content: center; font-size: 22px; flex-shrink: 0; box-shadow: 0 4px 20px rgba(34,211,238,0.3); }}
  .header-text h1 {{ font-size: 22px; font-weight: 700; color: var(--text); letter-spacing: -0.3px; }}
  .header-meta {{ display: flex; gap: 8px; margin-top: 6px; flex-wrap: wrap; align-items: center; }}
  .badge {{ display: inline-block; padding: 3px 10px; border-radius: 20px; font-size: 11px; letter-spacing: 0.3px; }}
  .badge-date {{ background: var(--accent-soft); border: 1px solid rgba(34,211,238,0.3); color: var(--accent); }}
  .badge-count {{ background: rgba(99,102,241,0.1); border: 1px solid rgba(99,102,241,0.3); color: #818cf8; }}
  .badge-source {{ background: transparent; color: var(--muted); font-size: 11px; padding: 0 4px; }}
  .summary-card {{ background: var(--card-bg); border: 1px solid var(--line); border-radius: 24px; padding: 28px 32px; margin-bottom: 32px; box-shadow: 0 20px 60px rgba(0,0,0,0.3); backdrop-filter: blur(12px); animation: fadeUp 0.5s ease 0.1s both; }}
  .summary-card h2 {{ font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: 1.6px; color: var(--accent); margin-bottom: 16px; }}
  .summary-text {{ font-size: 15px; line-height: 1.8; color: var(--text); }}
  .section {{ margin-bottom: 36px; animation: fadeUp 0.5s ease both; }}
  .section-title {{ display: flex; align-items: center; gap: 10px; font-size: 17px; font-weight: 700; color: var(--text); margin-bottom: 16px; padding-bottom: 12px; border-bottom: 1px solid var(--line); }}
  .section-icon {{ width: 28px; height: 28px; border-radius: 8px; display: flex; align-items: center; justify-content: center; font-size: 14px; flex-shrink: 0; background: var(--accent-soft); }}
  .news-card {{ background: var(--card-bg); border: 1px solid var(--line); border-radius: 24px; padding: 22px 26px; margin-bottom: 12px; box-shadow: 0 8px 30px rgba(0,0,0,0.2); backdrop-filter: blur(8px); transition: background 0.2s, border-color 0.2s, transform 0.2s; }}
  .news-card:hover {{ transform: translateY(-2px); box-shadow: 0 12px 40px rgba(0,0,0,0.3); border-color: rgba(34,211,238,0.3); }}
  .news-card.featured {{ border-left: 3px solid var(--accent); }}
  .news-card.featured:hover {{ border-color: var(--accent); }}
  .card-header {{ display: flex; align-items: center; gap: 8px; margin-bottom: 10px; }}
  .rank-badge {{ background: linear-gradient(135deg, var(--accent), #6366f1); color: #fff; font-weight: 700; font-size: 12px; padding: 2px 8px; border-radius: 6px; }}
  .emoji-icon {{ font-size: 18px; }}
  .card-header-row {{ display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }}
  .emoji-sm {{ font-size: 14px; }}
  .news-card h3 {{ font-size: 15px; font-weight: 600; color: var(--text); margin-bottom: 8px; line-height: 1.5; }}
  .journal-source {{ font-size: 12px; color: var(--accent); margin-bottom: 8px; opacity: 0.8; }}
  .news-card p {{ font-size: 13.5px; line-height: 1.75; color: var(--muted); }}
  .card-footer {{ margin-top: 12px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
  .tag {{ padding: 2px 9px; background: var(--accent-soft); border: 1px solid rgba(34,211,238,0.2); border-radius: 999px; font-size: 11px; color: var(--accent); }}
  .news-card a {{ font-size: 12px; color: var(--accent); text-decoration: none; opacity: 0.7; margin-left: auto; }}
  .news-card a:hover {{ opacity: 1; }}
  .utility-high {{ color: #34d399; font-size: 11px; font-weight: 600; padding: 2px 8px; background: rgba(52,211,153,0.12); border-radius: 4px; }}
  .utility-mid {{ color: #fbbf24; font-size: 11px; font-weight: 600; padding: 2px 8px; background: rgba(251,191,36,0.12); border-radius: 4px; }}
  .utility-low {{ color: var(--muted); font-size: 11px; font-weight: 600; padding: 2px 8px; background: rgba(156,163,175,0.1); border-radius: 4px; }}
  .utility-sm {{ font-size: 10px; }}
  .pico-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 12px; padding: 12px; background: rgba(15,17,23,0.6); border-radius: 14px; border: 1px solid var(--line); }}
  .pico-item {{ display: flex; gap: 8px; align-items: baseline; }}
  .pico-label {{ font-size: 10px; font-weight: 700; color: #fff; background: linear-gradient(135deg, var(--accent), #6366f1); padding: 2px 6px; border-radius: 4px; flex-shrink: 0; }}
  .pico-text {{ font-size: 12px; color: var(--muted); line-height: 1.4; }}
  .keywords-section {{ margin-bottom: 36px; }}
  .keywords {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }}
  .keyword {{ padding: 5px 14px; background: var(--accent-soft); border: 1px solid rgba(34,211,238,0.2); border-radius: 20px; font-size: 12px; color: var(--accent); cursor: default; transition: background 0.2s; }}
  .keyword:hover {{ background: rgba(34,211,238,0.2); }}
  .topic-section {{ margin-bottom: 36px; }}
  .topic-row {{ display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }}
  .topic-name {{ font-size: 13px; color: var(--muted); width: 100px; flex-shrink: 0; text-align: right; }}
  .topic-bar-bg {{ flex: 1; height: 8px; background: var(--line); border-radius: 4px; overflow: hidden; }}
  .topic-bar {{ height: 100%; background: linear-gradient(90deg, var(--accent), #6366f1); border-radius: 4px; transition: width 0.6s ease; }}
  .topic-count {{ font-size: 12px; color: var(--accent); width: 24px; }}
  .clinic-banner {{ margin-top: 48px; animation: fadeUp 0.5s ease 0.4s both; }}
  .clinic-links {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }}
  .clinic-link {{ display: flex; align-items: center; gap: 14px; padding: 18px 24px; background: var(--card-bg); border: 1px solid var(--line); border-radius: 24px; text-decoration: none; color: var(--text); transition: all 0.2s; box-shadow: 0 8px 30px rgba(0,0,0,0.2); backdrop-filter: blur(8px); }}
  .clinic-link:hover {{ border-color: var(--accent); transform: translateY(-2px); box-shadow: 0 12px 40px rgba(0,0,0,0.3); }}
  .clinic-icon {{ font-size: 28px; flex-shrink: 0; }}
  .clinic-name {{ font-size: 14px; font-weight: 600; color: var(--text); flex: 1; }}
  .clinic-arrow {{ font-size: 18px; color: var(--accent); font-weight: 700; }}
  footer {{ margin-top: 32px; padding-top: 22px; border-top: 1px solid var(--line); font-size: 11.5px; color: var(--muted); display: flex; justify-content: space-between; animation: fadeUp 0.5s ease 0.5s both; }}
  footer a {{ color: var(--muted); text-decoration: none; }}
  footer a:hover {{ color: var(--accent); }}
  @keyframes fadeDown {{ from {{ opacity: 0; transform: translateY(-16px); }} to {{ opacity: 1; transform: translateY(0); }} }}
  @keyframes fadeUp {{ from {{ opacity: 0; transform: translateY(16px); }} to {{ opacity: 1; transform: translateY(0); }} }}
  @media (max-width: 600px) {{ .container {{ padding: 36px 18px 60px; }} .summary-card, .news-card {{ padding: 20px 18px; }} .pico-grid {{ grid-template-columns: 1fr; }} footer {{ flex-direction: column; gap: 6px; text-align: center; }} .topic-name {{ width: 70px; font-size: 11px; }} .clinic-links {{ grid-template-columns: 1fr; }} }}
</style>
</head>
<body>
<div class="container">
  <header>
    <div class="logo">🧠</div>
    <div class="header-text">
      <h1>Addiction Brain &middot; 成癮醫學文獻日報</h1>
      <div class="header-meta">
        <span class="badge badge-date">📅 {date_display}</span>
        <span class="badge badge-count">📊 {total_count} 篇文獻</span>
        <span class="badge badge-source">Powered by PubMed + NVIDIA NIM Nemotron 3</span>
      </div>
    </div>
  </header>

  <div class="summary-card">
    <h2>📋 今日文獻趨勢</h2>
    <p class="summary-text">{summary}</p>
  </div>

  {"<div class='section'><div class='section-title'><span class='section-icon'>⭐</span>今日精選 TOP Picks</div>" + top_picks_html + "</div>" if top_picks_html else ""}

  {"<div class='section'><div class='section-title'><span class='section-icon'>📚</span>其他值得關注的文獻</div>" + all_papers_html + "</div>" if all_papers_html else ""}

  {"<div class='topic-section section'><div class='section-title'><span class='section-icon'>📊</span>主題分佈</div>" + topic_bars_html + "</div>" if topic_bars_html else ""}

  {"<div class='keywords-section section'><div class='section-title'><span class='section-icon'>🏷️</span>關鍵字</div><div class='keywords'>" + keywords_html + "</div></div>" if keywords_html else ""}

  <div class="clinic-banner">
    <div class="clinic-links">
      <a href="https://www.leepsyclinic.com/" class="clinic-link" target="_blank">
        <span class="clinic-icon">🏥</span>
        <span class="clinic-name">李政洋身心診所首頁</span>
        <span class="clinic-arrow">→</span>
      </a>
      <a href="https://blog.leepsyclinic.com/" class="clinic-link" target="_blank">
        <span class="clinic-icon">📨</span>
        <span class="clinic-name">訂閱電子報</span>
        <span class="clinic-arrow">→</span>
      </a>
    </div>
  </div>

  <footer>
    <span>摘要由 AI 產生，未經臨床審閱，請以原文為準。</span>
    <span>資料來源：PubMed &middot; 分析模型：{escape(analysis.get('analysis_model', '未使用'))}</span>
    <span><a href="https://github.com/u8901006/addiction-brain">GitHub</a></span>
  </footer>
</div>
</body>
</html>"""

    return html


def main():
    parser = argparse.ArgumentParser(
        description="Generate addiction medicine daily report HTML"
    )
    parser.add_argument("--input", required=True, help="Input papers JSON file")
    parser.add_argument("--output", required=True, help="Output HTML file")
    parser.add_argument(
        "--api-key", default=os.environ.get("NVIDIA_API_KEY", ""), help="NVIDIA API key"
    )
    args = parser.parse_args()

    papers_data = load_papers(args.input)
    if (
        not isinstance(papers_data, dict)
        or not isinstance(papers_data.get("papers"), list)
        or type(papers_data.get("count")) is not int
        or papers_data["count"] != len(papers_data["papers"])
    ):
        sys.exit("[ERROR] Invalid PubMed input; refusing to generate report")

    if not papers_data["papers"]:
        print("[INFO] PubMed search completed with no new papers", file=sys.stderr)
        analysis = {
            "date": papers_data["date"],
            "market_summary": "今日 PubMed 暫無新的成癮醫學文獻更新。請明天再查看。",
            "top_picks": [],
            "all_papers": [],
            "keywords": [],
            "topic_distribution": {},
        }
    else:
        if not args.api_key:
            sys.exit("[ERROR] Set NVIDIA_API_KEY or use --api-key")
        try:
            analysis = analyze_papers(args.api_key, papers_data)
        except BibliographyError as exc:
            sys.exit(f"[ERROR] {exc}")
        if not analysis:
            print("[ERROR] Analysis failed, cannot generate report", file=sys.stderr)
            sys.exit(1)

    html = generate_html(analysis)
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"[INFO] Report saved to {args.output}", file=sys.stderr)


if __name__ == "__main__":
    main()
