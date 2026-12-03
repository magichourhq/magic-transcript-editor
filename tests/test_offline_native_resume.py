"""Fail-closed Resume attribution; no editor, network or model run is claimed."""
from pathlib import Path
import tempfile
from datetime import datetime
import json
import shutil
import subprocess
import unittest
from unittest.mock import Mock, patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify_offline_install as offline


class OfflineNativeResumeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mte-native-resume-protocol-")
        self.addCleanup(temporary.cleanup)
        self.browser = offline.Browser.__new__(offline.Browser)
        self.browser.directory = Path(temporary.name)
        self.browser.receipt = {}
        self.browser.run = Mock(return_value={})
        self.project_id = "0123456789abcdef"
        self.job = {"id": "new-job", "project_id": self.project_id,
                    "kind": "transcribe", "status": "running",
                    "created_at": "2026-12-02T13:00:00.005000+00:00"}
        self.api = Mock()
        self.baseline = {"id": self.project_id, "words": [], "active_jobs": [],
                         "transcription_recovery": {"last_job_id": "old-job", "status": "interrupted", "can_resume": True}}
        self.before = {"url": "http://127.0.0.1:18765/?project=" + self.project_id,
                       "label": "Resume transcription"}
        self.event = {"trusted": True, "label": "Resume transcription"}
        self.request = {"path": "/api/projects/" + self.project_id + "/transcribe", "status": 202,
                        "responseJobId": "new-job", "click": self.event,
                        "requestEpochMs": datetime.fromisoformat("2026-12-02T13:00:00+00:00").timestamp() * 1000}
        self.configure()

    def configure(self, *, jobs=None, baseline=None, observed=None):
        self.api.project = Mock(side_effect=[self.baseline if baseline is None else baseline,
                                            {"active_jobs": [self.job] if jobs is None else jobs}])
        self.browser.evaluate = Mock(side_effect=[self.before, None, observed or {"click": self.event, "requests": [self.request]}])

    def resume(self):
        return self.browser.resume_transcription("http://127.0.0.1:18765", self.project_id,
                                                  self.api, "old-job")

    def test_fresh_page_trusted_resume_and_distinct_matching_job_are_required(self):
        self.assertEqual(self.resume(), "new-job")
        receipt = self.browser.receipt["browser_native_resume"]
        self.assertEqual(receipt["interrupted_job_id"], "old-job")
        self.assertEqual(receipt["resumed_job_id"], "new-job")
        self.assertEqual(receipt["click"], self.event)
        commands = self.browser.run.call_args_list
        self.assertEqual(commands[0].args, ("open", self.before["url"]))
        self.assertEqual(sum(call.args == ("click", "#transcribe-project") for call in commands), 1)

    def test_wrong_page_or_nonresume_label_never_clicks(self):
        for before in ({**self.before, "url": "http://127.0.0.1:18765/?project=foreign"},
                       {**self.before, "label": "Transcribe locally"},
                       {**self.before, "url": "https://foreign.invalid/?project=" + self.project_id},
                       {**self.before, "url": "http://127.0.0.1:18765/foreign?project=" + self.project_id}):
            with self.subTest(before=before):
                self.browser.evaluate = Mock(return_value=before)
                self.browser.run.reset_mock()
                with self.assertRaisesRegex(ValueError, "interrupted project"):
                    self.resume()
                self.assertFalse(any(call.args == ("click", "#transcribe-project")
                                     for call in self.browser.run.call_args_list))
                self.assertNotIn("browser_native_resume", self.browser.receipt)

    def test_foreign_stale_wrong_kind_or_finished_job_cannot_pass(self):
        for change in ({"id": "old-job"}, {"project_id": "foreign"},
                       {"kind": "export"}, {"status": "complete"}):
            with self.subTest(change=change):
                self.configure(jobs=[{**self.job, **change}])
                self.browser.evaluate = Mock(side_effect=[self.before, None])
                with self.assertRaisesRegex(ValueError, "does not match"):
                    self.resume()
                self.assertNotIn("browser_native_resume", self.browser.receipt)

    def test_multiple_active_jobs_cannot_be_silently_attributed_to_click(self):
        self.configure(jobs=[self.job, {**self.job, "id": "other-job"}])
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.resume()
        self.assertNotIn("browser_native_resume", self.browser.receipt)

    def test_existing_jobs_or_wrong_recovery_baseline_are_rejected_before_click(self):
        changes = [{"id": "foreign"}, {"words": [{"text": "already recognized"}]},
                   {"active_jobs": [{**self.job, "created_at": "2000-01-01T00:00:00+00:00"}]},
                   {"transcription_recovery": None},
                   {"transcription_recovery": {"last_job_id": "foreign", "status": "interrupted", "can_resume": True}},
                   {"transcription_recovery": {"last_job_id": "old-job", "status": "running", "can_resume": True}},
                   {"transcription_recovery": {"last_job_id": "old-job", "status": "interrupted", "can_resume": False}}]
        for change in changes:
            with self.subTest(change=change):
                self.configure(baseline={**self.baseline, **change})
                self.browser.run.reset_mock()
                with self.assertRaisesRegex(ValueError, "Pre-click"):
                    self.resume()
                self.assertFalse(any(call.args == ("click", "#transcribe-project")
                                     for call in self.browser.run.call_args_list))
                self.assertNotIn("browser_native_resume", self.browser.receipt)

    def test_actual_accepted_request_must_match_job_path_status_and_trusted_event(self):
        for change in ({"responseJobId": "unrelated"}, {"status": 200}, {"status": 403},
                       {"path": "/api/projects/foreign/transcribe"}, {"click": {"trusted": False}},
                       {"observerError": "invalid JSON"}, {"requestError": "connection lost"}):
            with self.subTest(change=change):
                self.configure(observed={"click": self.event, "requests": [{**self.request, **change}]})
                with self.assertRaisesRegex(ValueError, "accepted native Resume POST"):
                    self.resume()
                self.assertNotIn("browser_native_resume", self.browser.receipt)

    def test_missing_or_ambiguous_request_observation_cannot_pass(self):
        for requests in (None, [], [self.request, self.request]):
            with self.subTest(requests=requests):
                self.configure(observed={"click": self.event, "requests": requests})
                with self.assertRaisesRegex(ValueError, "missing or ambiguous"):
                    self.resume()
                self.assertNotIn("browser_native_resume", self.browser.receipt)

    def test_job_created_before_request_or_invalid_clock_is_rejected(self):
        for created in ("2000-01-01T00:00:00+00:00", "2026-12-02T13:00:00", "bad timestamp"):
            with self.subTest(created=created):
                self.configure(jobs=[{**self.job, "created_at": created}])
                with self.assertRaises(ValueError):
                    self.resume()
                self.assertNotIn("browser_native_resume", self.browser.receipt)
        self.configure(observed={"click": self.event, "requests": [{**self.request, "requestEpochMs": float("nan")}]})
        with self.assertRaisesRegex(ValueError, "request time"):
            self.resume()

    @unittest.skipUnless(shutil.which("node"), "Node is needed only to execute this bounded verifier-observer test")
    def test_observer_executes_and_preserves_actual_response_and_unrelated_fetch(self):
        self.resume()
        observer = self.browser.evaluate.call_args_list[1].args[0]
        program = r'''
const vm=require('node:vm'), fs=require('node:fs');
const {observer}=JSON.parse(fs.readFileSync(0,'utf8'));
(async()=>{
 const calls=[],listeners=[];
 const element={textContent:'Resume transcription',addEventListener:(type,fn,options)=>listeners.push({type,fn,options})};
 const originalFetch=async(input,options)=>{calls.push({input,options});return new Response(JSON.stringify({job_id:'new-job'}),{status:options?.method==='POST'?202:200});};
 const window={fetch:originalFetch};
 const context={window,document:{getElementById:()=>element},location:{href:'http://127.0.0.1:18765/',origin:'http://127.0.0.1:18765'},URL,Request,Reflect,
                performance:{timeOrigin:1000,now:()=>5}};
 vm.runInNewContext(observer,context);
 const get=await window.fetch('/api/bootstrap');
 const getBody=await get.json();
 const wrapperRetainedForUnrelatedGet=window.fetch!==originalFetch;
 listeners[0].fn({isTrusted:true,currentTarget:element});
 const response=await window.fetch('/api/projects/0123456789abcdef/transcribe',{method:'POST',headers:{'X-MTE-CSRF':'SYNTHETIC_TOKEN_NOT_TO_RECORD'}});
 const responseBody=await response.json();
 await new Promise(resolve=>setImmediate(resolve));
 process.stdout.write(JSON.stringify({calls,getBody,responseBody,wrapperRetainedForUnrelatedGet,
   restored:window.fetch===originalFetch,observed:window.__offlineResumeRequests,listenerOptions:listeners[0].options}));
})().catch(error=>{process.stderr.write(String(error));process.exitCode=1;});
'''
        completed = subprocess.run([shutil.which("node"), "-e", program], input=json.dumps({"observer": observer}),
                                   text=True, capture_output=True, timeout=10)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertTrue(result["wrapperRetainedForUnrelatedGet"] and result["restored"])
        self.assertEqual(result["getBody"], {"job_id": "new-job"})
        self.assertEqual(result["responseBody"], {"job_id": "new-job"})
        self.assertEqual(result["listenerOptions"], {"once": True, "capture": True})
        self.assertEqual(len(result["calls"]), 2)
        self.assertEqual(result["calls"][1]["options"]["headers"], {"X-MTE-CSRF": "SYNTHETIC_TOKEN_NOT_TO_RECORD"})
        self.assertEqual(result["observed"][0]["responseJobId"], "new-job")
        self.assertEqual(result["observed"][0]["status"], 202)
        self.assertNotIn("SYNTHETIC_TOKEN_NOT_TO_RECORD", json.dumps(result["observed"]))

    def test_untrusted_or_changed_control_label_does_not_produce_a_pass(self):
        for event in ({**self.event, "trusted": False}, {**self.event, "label": "Transcribe locally"}, None):
            with self.subTest(event=event):
                self.configure(observed={"click": event, "requests": [{**self.request, "click": event}]})
                with self.assertRaisesRegex(ValueError, "trusted click"):
                    self.resume()
                self.assertNotIn("browser_native_resume", self.browser.receipt)

    def test_missing_new_job_has_bounded_wait_and_no_pass_receipt(self):
        self.configure(jobs=[])
        with patch.object(offline.time, "monotonic", side_effect=[0, 1, 20]), \
             patch.object(offline.time, "sleep"):
            with self.assertRaisesRegex(TimeoutError, "distinct transcription job"):
                self.resume()
        self.assertNotIn("browser_native_resume", self.browser.receipt)


if __name__ == "__main__":
    unittest.main()
