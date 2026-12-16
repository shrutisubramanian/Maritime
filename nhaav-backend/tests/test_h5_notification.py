# pyrefly: ignore [missing-import]
"""H5 - Notification Delivery Tests"""
import hashlib
import os
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.main import app
from app.database import Base, get_db
from app.models.user import User, UserRole
from app.models.profile import Profile, VerificationStatus
from app.models.service import Service
from app.models.request import ServiceRequest, RequestStatus
from app.models.notification import Notification, NotificationType
from app.services.quote_service import QuoteService
from app.services.job_service import JobService
from app.services.review_service import ReviewService
from app.schemas.quote import QuoteCreate
from app.schemas.review import ReviewCreate

# The database is a temporary file under pytest's tmp_path_factory. The engine
# and the session factory are bound to it inside setup_db, so no engine exists
# at import time and the protected ./test_h5_notif.db file is never opened,
# changed or deleted.
TMP_DB_NAME = "test_h5_notif_test.db"
engine = None  # type: ignore[assignment]
TestingSessionLocal = None  # type: ignore[assignment]
_TEMP_DB_PATH = None

# The fixed database file this module must never create or modify. Its parent is
# the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_h5_notif.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check in TestDatabaseIsolation.
LEGACY_DB_SHA256 = "F9E3BD95836830DDDB60310AA3430222C25AFB4A228B730874376BF3060072C1"
LEGACY_DB_SIZE = 843776


def override_get_db():
    db = TestingSessionLocal()
    try: yield db
    finally: db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_db(tmp_path_factory):
    """Bind the module, and all its tests, to one temporary SQLite database.

    The module shares one database on purpose: the module-scoped db fixture and
    the tests intentionally share state. Teardown restores the exact previous
    get_db override, disposes the temporary engine and clears the module globals,
    even when setup or a test fails.
    """
    global engine, TestingSessionLocal, _TEMP_DB_PATH

    # Read before anything is installed, so teardown restores the exact previous
    # state, including "there was no override".
    _MISSING = object()
    previous = app.dependency_overrides.get(get_db, _MISSING)

    try:
        db_path = tmp_path_factory.mktemp("h5_notification") / TMP_DB_NAME
        _TEMP_DB_PATH = Path(db_path).resolve()
        assert str(_TEMP_DB_PATH) != os.path.abspath(LEGACY_DB_PATH), (
            "Fixture must not use the fixed legacy database path"
        )
        # Same SQLite setting as before: sessions are used across threads.
        # The temporary file starts empty, so create_all builds a clean schema.
        engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )
        TestingSessionLocal = sessionmaker(
            autocommit=False, autoflush=False, bind=engine
        )
        Base.metadata.create_all(bind=engine)
        app.dependency_overrides[get_db] = override_get_db

        yield
    finally:
        try:
            if previous is _MISSING:
                app.dependency_overrides.pop(get_db, None)
            else:
                app.dependency_overrides[get_db] = previous
        finally:
            try:
                if engine is not None:
                    engine.dispose()
            finally:
                engine = None
                TestingSessionLocal = None
                _TEMP_DB_PATH = None


@pytest.fixture(scope="module")
def db():
    s = TestingSessionLocal(); yield s; s.close()

def _cu(db, email, role="client"):
    u = User(email=email, password_hash="h", role=role, full_name="Test")
    db.add(u); db.commit(); db.refresh(u); return u

def _pu(db, email):
    u = _cu(db, email, UserRole.provider)
    p = Profile(user_id=u.id, company_name="Co "+email, verification_status=VerificationStatus.verified)
    db.add(p); db.commit()
    s = Service(provider_id=u.id, service_id="Hydraulic Repairs", port_id="Mumbai Port", name="Hydraulic Repairs", category="RM", is_active=True)
    db.add(s); db.commit()
    return u

def _rq(db, cu, title="T"):
    r = ServiceRequest(client_id=cu.id, title=title, service_type="Hydraulic Repairs", port="Mumbai Port", description="D", request_type="service", status=RequestStatus.open)
    db.add(r); db.commit(); db.refresh(r); return r

def _qt(db, pu, r, reset_status=True):
    if reset_status:
        r.status = RequestStatus.open
        db.commit()
    d = QuoteCreate(amount=5000, currency="USD", description="Q", delivery_time="5d")
    return QuoteService.create_quote(db=db, provider_id=pu.id, request_id=r.id, quote_data=d)

class TestCreateQuoteNotification:
    def test_client_notified(self, db):
        cu = _cu(db, "c_q_h5@t.com"); pu = _pu(db, "p_q_h5@t.com")
        r = _rq(db, cu); _qt(db, pu, r)
        n = db.query(Notification).filter(Notification.user_id==cu.id, Notification.type==NotificationType.quote).all()
        assert len(n)>=1 and any("New Quote Received" in x.title for x in n)

class TestAcceptQuoteNotification:
    def test_accepted_notified(self, db):
        cu = _cu(db, "c_a_h5@t.com")
        pa = _pu(db, "pa_a_h5@t.com"); pb = _pu(db, "pb_a_h5@t.com")
        r = _rq(db, cu, "A"); qa = _qt(db, pa, r); _qt(db, pb, r)
        db.query(Notification).delete(); db.commit()
        QuoteService.accept_quote(db, qa.id, cu.id)
        na = db.query(Notification).filter(Notification.user_id==pa.id, Notification.title=="Quote Accepted!").all()
        assert len(na)>=1

    def test_rejected_notified(self, db):
        cu = _cu(db, "c_r_h5@t.com")
        pa = _pu(db, "pa_r_h5@t.com"); pb = _pu(db, "pb_r_h5@t.com")
        r = _rq(db, cu, "R"); qa = _qt(db, pa, r); _qt(db, pb, r)
        db.query(Notification).delete(); db.commit()
        QuoteService.accept_quote(db, qa.id, cu.id)
        nb = db.query(Notification).filter(Notification.user_id==pb.id, Notification.title=="Quote Rejected").all()
        assert len(nb)>=1

class TestRejectQuoteNotification:
    def test_rejected_notified(self, db):
        cu = _cu(db, "c_rj_h5@t.com"); pu = _pu(db, "p_rj_h5@t.com")
        r = _rq(db, cu, "RJ"); q = _qt(db, pu, r)
        db.query(Notification).delete(); db.commit()
        QuoteService.reject_quote(db, q.id, cu.id)
        n = db.query(Notification).filter(Notification.user_id==pu.id, Notification.title=="Quote Rejected").all()
        assert len(n)>=1

class TestCompleteJobNotification:
    def _setup(self, db):
        c=uuid.uuid4().hex[:6]; p=uuid.uuid4().hex[:6]
        cu=_cu(db,"cc_"+c+"@t.com"); pu=_pu(db,"pc_"+p+"@t.com")
        r=_rq(db,cu,"C"+c); q=_qt(db,pu,r)
        QuoteService.accept_quote(db,q.id,cu.id)
        jobs=JobService.get_all_jobs_for_user(db,cu.id); assert len(jobs)>=1
        return cu,pu,jobs[0]
    def test_client_notified(self, db):
        cu,pu,j=self._setup(db)
        db.query(Notification).delete(); db.commit()
        JobService.complete_job(db,j.id,pu.id)
        n=db.query(Notification).filter(Notification.user_id==cu.id,Notification.title=="Job Completed").all()
        assert len(n)>=1
    def test_provider_notified(self, db):
        cu,pu,j=self._setup(db)
        db.query(Notification).delete(); db.commit()
        JobService.complete_job(db,j.id,cu.id)
        n=db.query(Notification).filter(Notification.user_id==pu.id,Notification.title=="Job Completed").all()
        assert len(n)>=1

class TestCancelJobNotification:
    def _setup(self, db):
        c=uuid.uuid4().hex[:6]; p=uuid.uuid4().hex[:6]
        cu=_cu(db,"ccl_"+c+"@t.com"); pu=_pu(db,"pcl_"+p+"@t.com")
        r=_rq(db,cu,"X"+c); q=_qt(db,pu,r)
        QuoteService.accept_quote(db,q.id,cu.id)
        jobs=JobService.get_all_jobs_for_user(db,cu.id); assert len(jobs)>=1
        return cu,pu,jobs[0]
    def test_client_notified(self, db):
        cu,pu,j=self._setup(db)
        db.query(Notification).delete(); db.commit()
        JobService.cancel_job(db,j.id,pu.id)
        n=db.query(Notification).filter(Notification.user_id==cu.id,Notification.title=="Job Cancelled").all()
        assert len(n)>=1
    def test_provider_notified(self, db):
        cu,pu,j=self._setup(db)
        db.query(Notification).delete(); db.commit()
        JobService.cancel_job(db,j.id,cu.id)
        n=db.query(Notification).filter(Notification.user_id==pu.id,Notification.title=="Job Cancelled").all()
        assert len(n)>=1

class TestCreateReviewNotification:
    def _setup(self, db):
        c=uuid.uuid4().hex[:6]; p=uuid.uuid4().hex[:6]
        cu=_cu(db,"crv_"+c+"@t.com"); pu=_pu(db,"prv_"+p+"@t.com")
        r=_rq(db,cu,"V"+c); q=_qt(db,pu,r)
        QuoteService.accept_quote(db,q.id,cu.id)
        jobs=JobService.get_all_jobs_for_user(db,cu.id); assert len(jobs)>=1
        JobService.complete_job(db,jobs[0].id,pu.id)
        return cu,pu,jobs[0]
    def test_provider_notified(self, db):
        cu,pu,j=self._setup(db)
        db.query(Notification).delete(); db.commit()
        rd=ReviewCreate(job_id=j.id,rating=5,comment="Great!")
        ReviewService.create_review(db,rd,cu.id)
        n=db.query(Notification).filter(Notification.user_id==pu.id,Notification.title=="New Review Received").all()
        assert len(n)>=1 and "5-star" in n[0].message


class TestDatabaseIsolation:
    """The module must run on a temporary database, never on the fixed file."""

    def test_engine_points_to_temporary_db_and_legacy_file_is_untouched(self):
        active_path = Path(engine.url.database).resolve()
        assert _TEMP_DB_PATH is not None, "setup_db did not bind a temporary database"
        assert active_path == _TEMP_DB_PATH, f"Engine uses {active_path}"
        assert active_path.name == TMP_DB_NAME
        assert active_path.exists()
        assert active_path != Path(LEGACY_DB_PATH).resolve()

        # TestingSessionLocal must yield sessions on that engine.
        session = TestingSessionLocal()
        try:
            assert session.bind.url == engine.url
        finally:
            session.close()

        # The FastAPI dependency override must yield a session on that engine.
        override_fn = app.dependency_overrides.get(get_db)
        assert override_fn is not None, "FastAPI get_db override is missing"
        generator = override_fn()
        override_session = next(generator)
        try:
            assert override_session.bind.url == engine.url
        finally:
            generator.close()

        # The fixed file must still exist and match its recorded baseline.
        assert os.path.exists(LEGACY_DB_PATH), "Legacy DB file should still exist (untouched)"
        assert os.path.getsize(LEGACY_DB_PATH) == LEGACY_DB_SIZE, (
            f"Legacy DB size changed: {os.path.getsize(LEGACY_DB_PATH)} != {LEGACY_DB_SIZE}"
        )
        with open(LEGACY_DB_PATH, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest().upper()
        assert digest == LEGACY_DB_SHA256, (
            f"Legacy DB content changed: {digest} != {LEGACY_DB_SHA256}"
        )
