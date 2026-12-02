from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.agents.followup_research import FollowupResearch
from app.agents.query_planner import QueryPlanner
from app.analysis.conflict_detector import ConflictDetector
from app.analysis.confidence_scorer import ConfidenceScorer
from app.analysis.normalizer import ClaimNormalizer
from app.config import get_settings
from app.extraction.claim_extractor import ClaimExtractor
from app.generation.report_generator import ReportGenerator
from app.retrieval.source_retriever import SourceRetriever
from app.schemas import Claim, ResearchPlan, ResearchRun, ResearchStatus, Source, VerificationResult
from app.storage import repositories as repo
from app.verification.verification_engine import VerificationEngine

logger = logging.getLogger("financial_research_agent.agents.research_orchestrator")

PIPELINE_VERSION = 7


_FINANCIAL_PURPOSES = ("revenue", "income", "profit", "margin", "eps", "earning", "debt", "cash", "ebitda", "growth", "financ")


def focus_searches_on_what_the_database_lacks(plan: ResearchPlan, limit: int) -> ResearchPlan:
    from datetime import date

    from app.datastore.research_source import _listed_ref
    from app.schemas import SourceType, SubQuery

    # Any NSE-listed company: its figures come from stored filings.
    held = {c.name for c in plan.companies if c.resolved and _listed_ref(c)}
    if not held:
        return plan
    year = date.today().year
    kept = [sq for sq in plan.sub_queries
            if not (sq.company in held or (sq.company is None and len(held) == 1))
            or not any(p in sq.purpose.lower() for p in _FINANCIAL_PURPOSES)]
    topics = (plan.risk_questions + plan.qualitative_questions)[:2]
    added = []
    for name in sorted(held):
        added.append(SubQuery(text=f"{name} key business risks and challenges {year}", purpose="risks", company=name,
                              target_source_types=[SourceType.WEB_ARTICLE]))
        added += [SubQuery(text=f"{name} {t} {year}", purpose="qualitative", company=name,
                           target_source_types=[SourceType.WEB_ARTICLE]) for t in topics]
        added.append(SubQuery(text=f"{name} latest news {year}", purpose="news", company=name,
                              target_source_types=[SourceType.WEB_ARTICLE]))
    existing = {sq.text.lower() for sq in kept}
    merged = kept + [sq for sq in added if sq.text.lower() not in existing]
    return plan.model_copy(update={"sub_queries": merged[:max(limit, len(held) * 2)]})


def prefer_database_numbers(claims: list[Claim], sources: list[Source]) -> list[Claim]:
    from app.schemas import ClaimType

    by_id = {s.source_id: s for s in sources}
    held = {s.metadata.get("company_name") for s in sources if s.metadata.get("from_database")}
    kept = []
    for claim in claims:
        src = by_id.get(claim.source_id)
        if (claim.claim_type == ClaimType.NUMERIC and claim.entity in held
                and not (src and src.metadata.get("from_database"))):
            continue
        kept.append(claim)
    if len(kept) < len(claims):
        logger.info("Dropped %d web-sourced numeric claims for companies held in the database", len(claims) - len(kept))
    return kept


class ResearchOrchestrator:
    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()
        self.query_planner = QueryPlanner()
        self.source_retriever = SourceRetriever()
        self.claim_extractor = ClaimExtractor()
        self.normalizer = ClaimNormalizer()
        self.verification_engine = VerificationEngine()
        self.conflict_detector = ConflictDetector()
        self.confidence_scorer = ConfidenceScorer()
        self.report_generator = ReportGenerator()
        self.followup_research = FollowupResearch()

    def run(self, query: str) -> ResearchRun:
        run = ResearchRun(query=query, status=ResearchStatus.PLANNING, pipeline_version=PIPELINE_VERSION)
        repo.save_research_run(self.db, run)
        logger.info("research_run_id=%s started query=%r", run.research_run_id, query)
        return self._execute(run)

    def start_async(self, query: str) -> ResearchRun:
        run = ResearchRun(query=query, status=ResearchStatus.PENDING, pipeline_version=PIPELINE_VERSION)
        repo.save_research_run(self.db, run)
        logger.info("research_run_id=%s queued query=%r", run.research_run_id, query)

        def _worker() -> None:
            from app.storage.database import get_session

            bg_db = get_session()
            try:
                ResearchOrchestrator(bg_db)._execute(run)
            except Exception:  # noqa: BLE001
                logger.exception("research_run_id=%s background execution crashed", run.research_run_id)
            finally:
                bg_db.close()

        threading.Thread(target=_worker, daemon=True, name=f"research-{run.research_run_id}").start()
        return run

    def _execute(self, run: ResearchRun) -> ResearchRun:
        try:
            self._touch(run, ResearchStatus.PLANNING)
            plan = focus_searches_on_what_the_database_lacks(self.query_planner.plan(run.query), self.settings.max_subqueries_per_plan)
            run.plan = plan
            self._touch(run, ResearchStatus.RETRIEVING)

            if not plan.companies or not any(c.resolved for c in plan.companies):
                run.status = ResearchStatus.FAILED
                run.error = (
                    "Could not resolve any company from the query. "
                    "Try including a clearer company name or ticker."
                )
                self._touch(run, run.status)
                return run

            all_sources: list[Source] = list(self.source_retriever.retrieve(self.db, run.research_run_id, plan))
            run.research_queries_used += len(plan.sub_queries)

            self._touch(run, ResearchStatus.EXTRACTING)
            claims = self.claim_extractor.extract(run.research_run_id, all_sources, plan)
            claims = prefer_database_numbers(self.normalizer.normalize(claims), all_sources)

            self._touch(run, ResearchStatus.VERIFYING)
            verifications = self._verify_and_score(claims, all_sources)

            claims, all_sources, verifications = self._followup_loop(run, plan, claims, all_sources, verifications)

            conflicts = self.conflict_detector.detect(claims)

            self._persist_pipeline_outputs(run.research_run_id, claims, verifications, conflicts)

            report = self.report_generator.generate(run.research_run_id, plan, claims, conflicts, all_sources)
            repo.save_report(self.db, run.research_run_id, report)

            run.status = ResearchStatus.COMPLETE
            self._touch(run, run.status)
            verdict_counts = {v: sum(1 for c in claims if c.verification_status and c.verification_status.value == v)
                               for v in ("supported", "contradicted", "insufficient")}
            logger.info(
                "research_run_id=%s complete: %d sources, %d claims (%s), %d conflicts, "
                "followup_iterations=%d, research_queries_used=%d",
                run.research_run_id, len(all_sources), len(claims), verdict_counts, len(conflicts),
                run.followup_iterations_used, run.research_queries_used,
            )
            return run
        except Exception as exc:  # noqa: BLE001
            logger.exception("research_run_id=%s failed", run.research_run_id)
            run.status = ResearchStatus.FAILED
            run.error = str(exc)
            self._touch(run, run.status)
            raise

    def _followup_loop(
        self,
        run: ResearchRun,
        plan: ResearchPlan,
        claims: list[Claim],
        sources: list[Source],
        verifications: dict[str, VerificationResult],
    ) -> tuple[list[Claim], list[Source], dict[str, VerificationResult]]:
        for _ in range(self.settings.max_followup_iterations):
            if run.research_queries_used >= self.settings.max_research_queries:
                logger.info("research_run_id=%s: max_research_queries reached, stopping follow-up loop", run.research_run_id)
                break

            sufficient, followup_sub_queries, reasoning = self.followup_research.assess(plan, claims)
            if sufficient or not followup_sub_queries:
                logger.info("research_run_id=%s: evidence deemed sufficient (%s)", run.research_run_id, reasoning)
                break

            self._touch(run, ResearchStatus.FOLLOWUP)
            run.followup_iterations_used += 1

            budget_left = self.settings.max_research_queries - run.research_queries_used
            followup_sub_queries = followup_sub_queries[: max(0, budget_left)]
            if not followup_sub_queries:
                break

            followup_plan = plan.model_copy(update={"sub_queries": followup_sub_queries, "companies": plan.companies})
            new_sources = self.source_retriever.retrieve(self.db, run.research_run_id, followup_plan)
            run.research_queries_used += len(followup_sub_queries)

            if not new_sources:
                logger.info("research_run_id=%s: follow-up retrieval returned no new sources, stopping", run.research_run_id)
                break

            new_claims = self.claim_extractor.extract(run.research_run_id, new_sources, plan)
            new_claims = prefer_database_numbers(self.normalizer.normalize(new_claims), sources + new_sources)
            new_verifications = self._verify_and_score(new_claims, new_sources)

            claims = claims + new_claims
            sources = sources + new_sources
            verifications.update(new_verifications)

        self._touch(run, ResearchStatus.VERIFYING)
        return claims, sources, verifications

    def _verify_and_score(self, claims: list[Claim], sources: list[Source]) -> dict[str, VerificationResult]:
        sources_by_id = {s.source_id: s for s in sources}
        results = self.verification_engine.verify_all(claims)
        verifications: dict[str, VerificationResult] = {}
        for claim, result in zip(claims, results):
            verifications[claim.claim_id] = result
            claim.verification_status = result.final_verdict
            claim.verification_reason = result.combined_reason
        self.confidence_scorer.score_all(claims, verifications, sources_by_id)
        return verifications

    def _persist_pipeline_outputs(self, research_run_id, claims, verifications, conflicts):
        for claim in claims:
            repo.save_claim(self.db, research_run_id, claim)
        for verification in verifications.values():
            repo.save_verification_result(self.db, research_run_id, verification)
        for conflict in conflicts:
            repo.save_conflict(self.db, research_run_id, conflict)

    def _touch(self, run: ResearchRun, status: ResearchStatus) -> None:
        run.status = status
        run.updated_at = datetime.now(timezone.utc)
        repo.save_research_run(self.db, run)
