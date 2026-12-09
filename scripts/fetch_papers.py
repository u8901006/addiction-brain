#!/usr/bin/env python3
"""
Fetch latest addiction medicine & psychology research papers from PubMed E-utilities API.
Targets top addiction journals (Q1-Q2) and covers substance use, behavioral addictions,
clinical psychology, and public health topics.
"""

import json
import sys
import os
import argparse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from urllib.request import urlopen, Request
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from email.utils import parsedate_to_datetime
import time

PUBMED_SEARCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
PUBMED_FETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"

JOURNALS = [
    "Addiction",
    "Addictive Behaviors",
    "Drug Alcohol Depend",
    "Psychol Addict Behav",
    "J Behav Addict",
    "J Addict Med",
    "Am J Addict",
    "Addict Res Theory",
    "Int J Ment Health Addict",
    "Nicotine Tob Res",
    "J Stud Alcohol Drugs",
    "Subst Use Misuse",
    "Addict Biol",
    "Eur Addict Res",
    "Alcohol Alcohol",
    "Am J Drug Alcohol Abuse",
    "Drug Alcohol Rev",
    "Sexual Abuse",
    "Arch Sex Behav",
    "J Sex Marital Ther",
]

TOPICS = [
    "addiction",
    "substance use disorder",
    "alcohol use disorder",
    "alcohol dependence",
    "alcohol misuse",
    "binge drinking",
    "opioid use disorder",
    "behavioral addiction",
    "gambling disorder",
    "problem gambling",
    "pathological gambling",
    "gaming disorder",
    "internet addiction",
    "smartphone addiction",
    "compulsive sexual behavior",
    "hypersexuality",
    "sexual addiction",
    "problematic sexual behavior",
    "problematic pornography use",
    "voyeuristic disorder",
    "voyeurism",
    "pedophilic disorder",
    "pedophilia",
    "image-based sexual abuse",
    "non-consensual recording",
    "technology-facilitated sexual violence",
    "nicotine dependence",
    "cannabis use disorder",
    "cannabis dependence",
    "ketamine misuse",
    "ketamine dependence",
    "ketamine use disorder",
    "GHB misuse",
    "GHB dependence",
    "gamma-hydroxybutyrate",
    "etomidate misuse",
    "etomidate dependence",
    "fentanyl misuse",
    "fentanyl use disorder",
    "fentanyl dependence",
    "fentanyl overdose",
    "opioid overdose",
    "naloxone",
    "craving",
    "withdrawal",
    "relapse prevention",
    "harm reduction",
    "buprenorphine",
    "naltrexone",
    "methadone",
    "acamprosate",
    "motivational interviewing",
    "contingency management",
    "dual diagnosis",
    "impulsivity",
    "compulsivity",
    "reward processing",
    "emotion regulation",
    "trauma",
    "dissociation",
    "suicidality",
    "forensic psychiatry",
    "risk assessment",
    "recidivism",
    "screening",
    "brief intervention",
    "CBT",
    "mindfulness",
    "ACT",
    "pharmacotherapy",
]

EXTRA_SEARCH_TEMPLATES = [
    '("compulsive sexual behavior"[tiab] OR "sexual addiction"[tiab] OR hypersexuality[tiab] OR "problematic sexual behavior"[tiab]) AND (treatment[tiab] OR prevalence[tiab] OR comorbidity[tiab])',
    '("compulsive sexual behavior"[tiab] OR hypersexuality[tiab] OR "sexual addiction"[tiab]) AND (trauma[tiab] OR PTSD[tiab] OR dissociation[tiab] OR "childhood adversity"[tiab] OR shame[tiab] OR "emotion regulation"[tiab])',
    '("compulsive sexual behavior"[tiab] OR "sexual addiction"[tiab] OR hypersexuality[tiab]) AND (pornography[tiab] OR "problematic pornography use"[tiab] OR "online sexual behavior"[tiab] OR cybersex[tiab])',
    '("gambling disorder"[tiab] OR "problem gambling"[tiab] OR "pathological gambling"[tiab]) AND (screening[tiab] OR treatment[tiab] OR prevalence[tiab] OR comorbidity[tiab] OR intervention[tiab])',
    '("gambling disorder"[tiab] OR "problem gambling"[tiab] OR "pathological gambling"[tiab]) AND (depression[tiab] OR anxiety[tiab] OR suicid*[tiab] OR "substance use"[tiab] OR alcohol[tiab] OR ADHD[tiab])',
    '("gambling disorder"[tiab] OR "problem gambling"[tiab]) AND (screening[tiab] OR "brief screening"[tiab] OR questionnaire[tiab]) AND ("mental health"[tiab] OR psychiatry[tiab] OR "primary care"[tiab])',
    '("voyeuristic disorder"[tiab] OR voyeurism[tiab] OR "voyeuristic behavior"[tiab]) AND (assessment[tiab] OR treatment[tiab] OR forensic[tiab] OR psychiatry[tiab] OR comorbidity[tiab] OR risk[tiab])',
    '(voyeurism[tiab] OR "voyeuristic disorder"[tiab] OR "sexual offending"[tiab]) AND (recidivism[tiab] OR "risk assessment"[tiab] OR forensic[tiab] OR treatment[tiab] OR criminology[tiab])',
    '("pedophilic disorder"[tiab] OR pedophilia[tiab] OR "minor-attracted persons"[tiab]) AND (assessment[tiab] OR treatment[tiab] OR prevention[tiab] OR psychotherapy[tiab] OR neurobiology[tiab] OR forensic[tiab])',
    '("pedophilic disorder"[tiab] OR pedophilia[tiab] OR "minor-attracted persons"[tiab]) AND ("child sexual abuse material"[tiab] OR "child sexual exploitation material"[tiab] OR CSAM[tiab] OR "child pornography"[tiab]) AND (forensic[tiab] OR treatment[tiab] OR risk[tiab] OR prevention[tiab])',
    '("pedophilic disorder"[tiab] OR pedophilia[tiab]) AND (cognition[tiab] OR "executive function"[tiab] OR empathy[tiab] OR impulsivity[tiab] OR neuroimaging[tiab] OR "risk assessment"[tiab])',
    '("image-based sexual abuse"[tiab] OR "non-consensual intimate image"[tiab] OR "non-consensual recording"[tiab] OR "covert recording"[tiab] OR "illicit filming"[tiab] OR "surreptitious recording"[tiab] OR "technology-facilitated sexual violence"[tiab]) AND (forensic[tiab] OR psychiatry[tiab] OR victimization[tiab] OR offender*[tiab] OR prevention[tiab] OR legal[tiab])',
    '(voyeurism[tiab] OR "voyeuristic disorder"[tiab] OR "image-based sexual abuse"[tiab] OR "non-consensual recording"[tiab]) AND (digital[tiab] OR online[tiab] OR filming[tiab] OR recording[tiab] OR smartphone[tiab])',
    '("alcohol use disorder"[tiab] OR "alcohol dependence"[tiab] OR "alcohol misuse"[tiab] OR alcoholism[tiab]) AND (treatment[tiab] OR pharmacotherapy[tiab] OR psychotherapy[tiab] OR relapse[tiab] OR withdrawal[tiab])',
    '("alcohol use disorder"[tiab] OR "alcohol dependence"[tiab]) AND (depression[tiab] OR anxiety[tiab] OR PTSD[tiab] OR suicid*[tiab] OR insomnia[tiab] OR "psychiatric comorbidity"[tiab])',
    '(ketamine[tiab]) AND ("alcohol use disorder"[tiab] OR "alcohol dependence"[tiab] OR alcoholism[tiab]) AND (craving[tiab] OR abstinence[tiab] OR relapse[tiab] OR treatment[tiab])',
    '("gamma-hydroxybutyrate"[tiab] OR "gamma hydroxybutyrate"[tiab] OR GHB[tiab] OR GBL[tiab] OR "1,4-butanediol"[tiab]) AND (misuse[tiab] OR dependence[tiab] OR withdrawal[tiab] OR intoxication[tiab] OR overdose[tiab] OR treatment[tiab])',
    '("gamma-hydroxybutyrate"[tiab] OR GHB[tiab] OR GBL[tiab]) AND (withdrawal[tiab] OR detoxification[tiab] OR benzodiazepine*[tiab] OR baclofen[tiab] OR ICU[tiab] OR delirium[tiab])',
    '("cannabis use disorder"[tiab] OR "marijuana use disorder"[tiab] OR "cannabis dependence"[tiab] OR "heavy cannabis use"[tiab]) AND (treatment[tiab] OR withdrawal[tiab] OR comorbidity[tiab] OR cognition[tiab] OR psychosis[tiab])',
    '("cannabis use disorder"[tiab] OR "cannabis dependence"[tiab]) AND (anxiety[tiab] OR depression[tiab] OR psychosis[tiab] OR bipolar[tiab] OR ADHD[tiab] OR sleep[tiab])',
    '(ketamine[tiab]) AND (misuse[tiab] OR abuse[tiab] OR dependence[tiab] OR "use disorder"[tiab] OR recreational[tiab] OR addiction[tiab]) AND (cognition[tiab] OR cystitis[tiab] OR depression[tiab] OR withdrawal[tiab] OR treatment[tiab])',
    '(ketamine[tiab]) AND (cystitis[tiab] OR "lower urinary tract"[tiab] OR uropathy[tiab] OR bladder[tiab]) AND (misuse[tiab] OR abuse[tiab] OR dependence[tiab])',
    '(ketamine[tiab]) AND (misuse[tiab] OR dependence[tiab] OR addiction[tiab]) AND (depression[tiab] OR anxiety[tiab] OR psychosis[tiab] OR dissociation[tiab] OR suicid*[tiab])',
    '(etomidate[tiab]) AND (abuse[tiab] OR misuse[tiab] OR dependence[tiab] OR addiction[tiab] OR withdrawal[tiab] OR intoxication[tiab])',
    '(etomidate[tiab]) AND ("adrenal suppression"[tiab] OR cortisol[tiab] OR intoxication[tiab] OR dependence[tiab] OR withdrawal[tiab])',
    '(etomidate[tiab]) AND ("case report"[Publication Type] OR "case reports"[tiab] OR series[tiab] OR toxicology[tiab] OR emergency[tiab])',
    '(("alcohol use disorder"[tiab] OR "cannabis use disorder"[tiab] OR ketamine[tiab] OR GHB[tiab] OR gambling[tiab] OR "compulsive sexual behavior"[tiab]) AND (depression[tiab] OR anxiety[tiab] OR PTSD[tiab] OR ADHD[tiab] OR bipolar[tiab] OR insomnia[tiab] OR suicid*[tiab])) AND (treatment[tiab] OR screening[tiab] OR psychotherapy[tiab] OR pharmacotherapy[tiab])',
    '(("gambling disorder"[tiab] OR "compulsive sexual behavior"[tiab] OR "cannabis use disorder"[tiab] OR "alcohol use disorder"[tiab] OR ketamine[tiab]) AND (impulsivity[tiab] OR compulsivity[tiab] OR "reward processing"[tiab] OR craving[tiab] OR "decision making"[tiab])) AND (neurobiology[tiab] OR neuroimaging[tiab] OR intervention[tiab] OR treatment[tiab])',
    '(("voyeuristic disorder"[tiab] OR voyeurism[tiab] OR "pedophilic disorder"[tiab] OR pedophilia[tiab] OR "image-based sexual abuse"[tiab] OR "non-consensual recording"[tiab]) AND (forensic[tiab] OR psychiatry[tiab] OR risk[tiab] OR recidivism[tiab] OR prevention[tiab] OR treatment[tiab]))',
    '(fentanyl[tiab]) AND ("use disorder"[tiab] OR misuse[tiab] OR dependence[tiab] OR overdose[tiab] OR addiction[tiab]) AND (treatment[tiab] OR naloxone[tiab] OR buprenorphine[tiab] OR methadone[tiab] OR prevention[tiab] OR "harm reduction"[tiab])',
    '("fentanyl overdose"[tiab] OR "opioid overdose"[tiab]) AND (naloxone[tiab] OR prevention[tiab] OR "harm reduction"[tiab] OR emergency[tiab] OR "take-home naloxone"[tiab])',
    '("fentanyl use disorder"[tiab] OR "fentanyl dependence"[tiab] OR ("fentanyl"[tiab] AND addiction[tiab])) AND (treatment[tiab] OR withdrawal[tiab] OR pharmacotherapy[tiab] OR "medication-assisted treatment"[tiab])',
    '(fentanyl[tiab]) AND (polysubstance[tiab] OR "xylazine"[tiab] OR "heroin"[tiab] OR "counterfeit"[tiab] OR "illicitly manufactured"[tiab]) AND (overdose[tiab] OR mortality[tiab] OR epidemiology[tiab] OR treatment[tiab])',
]

HEADERS = {"User-Agent": "AddictionBrainBot/1.0 (research aggregator)"}


def build_query(days: int = 7, max_journals: int = 15) -> str:
    journal_part = " OR ".join([f'"{j}"[Journal]' for j in JOURNALS[:max_journals]])
    lookback = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y/%m/%d")
    date_part = f'"{lookback}"[Date - Publication] : "3000"[Date - Publication]'
    return f"({journal_part}) AND {date_part}"


def build_extra_queries(days: int = 7) -> list[str]:
    lookback = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y/%m/%d")
    date_part = f'"{lookback}"[Date - Publication] : "3000"[Date - Publication]'
    queries = []
    for template in EXTRA_SEARCH_TEMPLATES:
        queries.append(f"({template}) AND {date_part}")
    return queries


class PubMedError(RuntimeError):
    """A search or fetch did not complete; this is not a zero-result day."""


MAX_ATTEMPTS = 4
MAX_RETRY_DELAY = 60
REQUEST_INTERVAL = 0.4  # Stay below NCBI's unauthenticated 3 requests/sec limit.


def retry_delay(retry_after: str | None, attempt: int) -> float:
    delay = 2 ** attempt
    if retry_after:
        try:
            seconds = int(retry_after)
        except ValueError:
            try:
                deadline = parsedate_to_datetime(retry_after)
                seconds = (deadline - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                return delay
        # Do not retry sooner than the server asks. If it asks for longer than
        # our budget, stop the run instead.
        delay = max(delay, seconds)
    return delay


def pubmed_request(endpoint: str, params: dict, operation: str, timeout: int) -> str:
    params = {"db": "pubmed", **params}
    api_key = os.environ.get("NCBI_API_KEY")
    if api_key:
        params["api_key"] = api_key
    request = Request(f"{endpoint}?{urlencode(params)}", headers=HEADERS)
    for attempt in range(MAX_ATTEMPTS):
        time.sleep(REQUEST_INTERVAL)
        retry_after = None
        try:
            with urlopen(request, timeout=timeout) as response:
                return response.read().decode("utf-8")
        except HTTPError as exc:
            with exc:
                failure = f"HTTP {exc.code}"
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                if exc.code not in {429, 500, 502, 503, 504}:
                    raise PubMedError(f"{operation}: {failure}") from None
        except (URLError, TimeoutError, ConnectionError) as exc:
            failure = type(exc).__name__
        if attempt + 1 == MAX_ATTEMPTS:
            raise PubMedError(f"{operation}: {failure} after {MAX_ATTEMPTS} attempts")
        delay = retry_delay(retry_after, attempt)
        if delay > MAX_RETRY_DELAY:
            raise PubMedError(f"{operation}: {failure}; Retry-After exceeds retry budget")
        print(f"[WARN] {operation}: {failure}; retrying in {delay:.1f}s", file=sys.stderr)
        time.sleep(delay)


def search_papers(query: str, retmax: int = 50) -> list[str]:
    response = pubmed_request(
        PUBMED_SEARCH,
        {"term": query, "retmax": retmax, "sort": "date", "retmode": "json"},
        "PubMed search",
        timeout=30,
    )
    try:
        result = json.loads(response)["esearchresult"]
        pmids = result["idlist"]
        count = int(result["count"])
        if (
            "error" in result
            or count < 0
            or not isinstance(pmids, list)
            or len(pmids) != min(count, retmax)
            or any(not isinstance(pmid, str) or not pmid.isdecimal() for pmid in pmids)
        ):
            raise ValueError("invalid PMID list")
        return pmids
    except (KeyError, TypeError, ValueError) as exc:
        raise PubMedError("PubMed search returned invalid or incomplete results") from exc


def fetch_details(pmids: list[str]) -> list[dict]:
    if not pmids:
        return []
    xml_data = pubmed_request(
        PUBMED_FETCH, {"id": ",".join(pmids), "retmode": "xml"}, "PubMed fetch", timeout=60
    )
    papers = []
    try:
        root = ET.fromstring(xml_data)
        if root.tag != "PubmedArticleSet" or root.find(".//ERROR") is not None:
            raise PubMedError("PubMed fetch returned an unexpected response")
        for article in root:
            if article.tag == "PubmedArticle":
                medline = article.find("MedlineCitation")
                art = medline.find("Article") if medline is not None else None
            elif article.tag == "PubmedBookArticle":
                medline = art = article.find("BookDocument")
            else:
                continue
            if art is None:
                continue

            title_el = art.find("ArticleTitle")
            title = (
                (title_el.text or "").strip()
                if title_el is not None and title_el.text
                else ""
            )

            abstract_parts = []
            for abs_el in art.findall(".//Abstract/AbstractText"):
                label = abs_el.get("Label", "")
                text = "".join(abs_el.itertext()).strip()
                if label and text:
                    abstract_parts.append(f"{label}: {text}")
                elif text:
                    abstract_parts.append(text)
            abstract = " ".join(abstract_parts)[:2000]

            journal_el = art.find("Journal/Title")
            if journal_el is None:
                journal_el = art.find("Book/BookTitle")
            journal = (
                (journal_el.text or "").strip()
                if journal_el is not None and journal_el.text
                else ""
            )

            pub_date = art.find(".//PubDate")
            date_str = ""
            if pub_date is not None:
                year = pub_date.findtext("Year", "")
                month = pub_date.findtext("Month", "")
                day = pub_date.findtext("Day", "")
                parts = [p for p in [year, month, day] if p]
                date_str = " ".join(parts)

            pmid_el = medline.find("PMID")
            pmid = pmid_el.text if pmid_el is not None else ""
            link = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else ""

            keywords = []
            for kw in medline.findall(".//KeywordList/Keyword"):
                if kw.text:
                    keywords.append(kw.text.strip())

            papers.append(
                {
                    "pmid": pmid,
                    "title": title,
                    "journal": journal,
                    "date": date_str,
                    "abstract": abstract,
                    "url": link,
                    "keywords": keywords,
                }
            )
    except ET.ParseError as e:
        raise PubMedError("PubMed fetch returned malformed XML") from e

    returned = {paper["pmid"] for paper in papers}
    if returned != set(pmids) or len(papers) != len(returned):
        raise PubMedError("PubMed fetch did not return exactly the requested PMIDs")
    return papers


def load_published_pmids(pmid_file: str, keep_days: int = 7) -> set[str]:
    if not os.path.exists(pmid_file):
        return set()
    try:
        with open(pmid_file, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return set()
    cutoff = (datetime.now(timezone(timedelta(hours=8))) - timedelta(days=keep_days)).strftime("%Y-%m-%d")
    pmids = set()
    for entry in data:
        if entry.get("date", "") >= cutoff:
            for pid in entry.get("pmids", []):
                pmids.add(str(pid))
    print(f"[INFO] Loaded {len(pmids)} published PMIDs (last {keep_days} days)", file=sys.stderr)
    return pmids


def save_published_pmids(pmid_file: str, date_str: str, pmids: list[str], keep_days: int = 7):
    data = []
    if os.path.exists(pmid_file):
        try:
            with open(pmid_file, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            data = []
    cutoff = (datetime.now(timezone(timedelta(hours=8))) - timedelta(days=keep_days)).strftime("%Y-%m-%d")
    data = [e for e in data if e.get("date", "") >= cutoff]
    data.append({"date": date_str, "pmids": [str(p) for p in pmids]})
    with open(pmid_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"[INFO] Saved {len(pmids)} PMIDs for {date_str} to {pmid_file}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description="Fetch addiction papers from PubMed")
    parser.add_argument("--days", type=int, default=7, help="Lookback days")
    parser.add_argument(
        "--max-papers", type=int, default=40, help="Max papers to fetch"
    )
    parser.add_argument("--output", default="-", help="Output file (- for stdout)")
    parser.add_argument("--json", action="store_true", help="Output as JSON")
    parser.add_argument("--pmid-file", default="docs/published_pmids.json", help="Published PMIDs tracking file")
    parser.add_argument("--keep-days", type=int, default=7, help="Days to keep published PMID history")
    args = parser.parse_args()

    query = build_query(days=args.days)
    print(
        f"[INFO] Searching PubMed for addiction papers from last {args.days} days...",
        file=sys.stderr,
    )

    all_pmids = search_papers(query, retmax=args.max_papers)
    print(f"[INFO] Journal search found {len(all_pmids)} papers", file=sys.stderr)

    print(
        f"[INFO] Running {len(EXTRA_SEARCH_TEMPLATES)} extra topic searches...",
        file=sys.stderr,
    )
    extra_queries = build_extra_queries(days=args.days)
    for i, eq in enumerate(extra_queries):
        extra_pmids = search_papers(eq, retmax=10)
        new_pmids = [p for p in extra_pmids if p not in all_pmids]
        if new_pmids:
            print(
                f"[INFO] Extra search {i+1}/{len(extra_queries)}: +{len(new_pmids)} new papers",
                file=sys.stderr,
            )
            all_pmids.extend(new_pmids)

    all_pmids = all_pmids[: args.max_papers * 2]
    print(f"[INFO] Total unique PMIDs before dedup: {len(all_pmids)}", file=sys.stderr)

    published = load_published_pmids(args.pmid_file, keep_days=args.keep_days)
    if published:
        before = len(all_pmids)
        all_pmids = [p for p in all_pmids if p not in published]
        print(f"[INFO] Deduplicated: {before} → {len(all_pmids)} (removed {before - len(all_pmids)} already published)", file=sys.stderr)

    # A verified zero-result day uses the same output path as a normal day.
    papers = fetch_details(all_pmids)
    print(f"[INFO] Fetched details for {len(papers)} papers", file=sys.stderr)

    output_data = {
        "date": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d"),
        "count": len(papers),
        "papers": papers,
    }

    out_str = json.dumps(output_data, ensure_ascii=False, indent=2)

    if args.output == "-":
        print(out_str)
    else:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(out_str)
        print(f"[INFO] Saved to {args.output}", file=sys.stderr)

    published_pmids_to_save = [p["pmid"] for p in papers if p.get("pmid")]
    if not published_pmids_to_save:
        return
    pmid_dir = os.path.dirname(args.pmid_file)
    if pmid_dir:
        os.makedirs(pmid_dir, exist_ok=True)
    save_published_pmids(args.pmid_file, output_data["date"], published_pmids_to_save, keep_days=args.keep_days)


if __name__ == "__main__":
    try:
        main()
    except PubMedError as exc:
        sys.exit(f"[ERROR] {exc}")
