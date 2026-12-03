"""Delayed real UI-handler responses must retain their original project scope."""
import json
import subprocess
import unittest

from tests import test_caption_conflicts as caption_tests

APP, HARNESS, NODE = caption_tests.APP, caption_tests.HARNESS, caption_tests.NODE


@unittest.skipUnless(NODE, 'Node required for isolated UI-handler verification')
class AsyncNavigationTests(unittest.TestCase):
    def setUp(self):
        fixtures = caption_tests.CaptionConflictTests(methodName='runTest')
        fixtures.setUp()
        self.fixtures = fixtures.fixtures

    def run_js(self, source):
        harness = HARNESS.replace('  startJob = async (kind, url)',
                                  '  const originalStartJob = startJob;\n  startJob = async (kind, url)')
        prefix = r'''
          startJob = originalStartJob;
          renderProject = () => {}; renderProjects = () => {};
          renderRuntime = () => {}; renderMode = () => {}; renderCuts = () => {};
          const originalPollJob = pollJob;
          pollJob = async () => { probe.polled = state.activeJob; };
          const A = {...fixtures.before, id:'projectA', title:'Project A'};
          const B = {...fixtures.before, id:'projectB', title:'Project B'};
          const deferred = () => {let resolve, reject; const promise = new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};};
          setProject(fixtures.before);
        '''
        result = subprocess.run([NODE, '-e', harness, str(APP), prefix + source, json.dumps(self.fixtures)],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_later_project_choice_wins_when_earlier_response_arrives_last(self):
        self.run_js(r'''
          const a=deferred(),b=deferred();
          api = (url) => url.endsWith('/projectA') ? a.promise : b.promise;
          const first=openProject(A.id), second=openProject(B.id);
          b.resolve({project:B}); await second;
          assert.equal(state.project.id,B.id);
          a.resolve({project:A}); assert.equal(await first,false);
          assert.equal(state.project.id,B.id);
        ''')

    def test_setting_imported_or_updated_project_invalidates_older_navigation(self):
        self.run_js(r'''
          const a=deferred(); api=()=>a.promise;
          const first=openProject(A.id); setProject(B);
          a.resolve({project:A}); assert.equal(await first,false);
          assert.equal(state.project.id,B.id);
        ''')

    def test_failed_older_request_does_not_report_an_error_for_newer_choice(self):
        self.run_js(r'''
          const a=deferred(); api=()=>a.promise;
          const first=openProject(A.id); setProject(B);
          a.reject(new Error('Old request failed')); assert.equal(await first,false);
          assert.equal(state.project.id,B.id);
        ''')

    def test_pending_job_blocks_duplicate_start_navigation_and_older_response(self):
        self.run_js(r'''
          const a=deferred(),job=deferred(); let gets=0,posts=0;
          api=(url,options={})=>{if(options.method==='POST'){posts++;return job.promise;}gets++;return a.promise;};
          const stale=openProject(A.id);
          const sourceId=state.project.id, revision=state.project.revision;
          const running=startJob('export',projectUrl('/export'));
          assert.equal(state.pendingJob.id,sourceId);
          assert.equal(await startJob('export',projectUrl('/export')),false);
          assert.equal(await openProject(B.id),false);
          assert.equal(gets,1); assert.equal(posts,1);
          a.resolve({project:A}); assert.equal(await stale,false);
          // A same-project save after dispatch must not relabel the snapshot.
          state.project={...state.project,revision:revision+1};
          job.resolve({job_id:'actual-job-for-source'}); assert.equal(await running,true);
          assert.equal(state.pendingJob,null);
          assert.equal(state.activeJob.project_id,sourceId);
          assert.equal(state.activeJob.revision,revision);
        ''')

    def test_failed_job_start_releases_pending_state_for_retry(self):
        self.run_js(r'''
          api=async()=>{throw new Error('Disconnected while starting');};
          assert.equal(await startJob('export',projectUrl('/export')),false);
          assert.equal(state.pendingJob,null); assert.equal(state.activeJob,null);
          api=async()=>({job_id:'retry'});
          assert.equal(await startJob('export',projectUrl('/export')),true);
          assert.equal(state.activeJob.id,'retry');
        ''')

    def test_late_job_refresh_keeps_newer_project_and_names_original_result(self):
        self.run_js(r'''
          pollJob=originalPollJob;
          setProject(A);
          state.activeJob={id:'jobA',kind:'export',project_id:A.id,revision:A.revision,title:A.title,failures:0,payload:{}};
          const refresh=deferred(), requested=deferred();
          api=async(url)=>{
            if(url.includes('/api/jobs/'))return {status:'complete',result:{},progress:1};
            requested.resolve(); return refresh.promise;
          };
          const poll=pollJob(); await requested.promise;
          setProject(B); refresh.resolve({project:A}); await poll;
          assert.equal(state.project.id,B.id);
          assert.ok(probe.toasts.at(-1).includes('Project A'));
          assert.ok(!probe.toasts.at(-1).includes('Your exports are ready'));
        ''')


if __name__ == '__main__':
    unittest.main()
