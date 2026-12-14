"""Run schema, HTTPS Git, retrieval and packaged-binary acceptance for CI."""
from pathlib import Path
import argparse
import os
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('binary', type=Path)
parser.add_argument('--tag', default=os.environ.get('OKF_RELEASE_TAG') or None)
args = parser.parse_args()
binary = args.binary.resolve()


def run(script, *arguments):
    subprocess.run([sys.executable, str(root / 'scripts' / script), *map(str, arguments)], check=True)


run('check_support.py')
run('check_upstream_tests.py')
run('check_ecosystem.py', binary)
run('check_schema.py', binary)
run('check_lexical_workflow.py', binary)
run('check_topic.py', binary)
run('check_topic_adversarial.py', binary, root / 'target/verification/topic-adversarial.json')
run('evaluate_topic.py', binary, root / 'target/verification/topic.json')
run('check_relations.py', binary)
run('evaluate_lexical_index.py', binary, root / 'target/verification/lexical-index.json')
run('check_excerpt_evaluation.py')
run('check_maintenance.py')
run('evaluate_maintenance.py', binary)
run('evaluate_excerpts.py', binary, root / 'target/verification/excerpts.json', '--require-no-regression')
run('evaluate_excerpts.py', binary, root / 'target/verification/evidence.json', '--evidence', '--require-no-regression')
run('check_agent_budgets.py', binary)
run('evaluate_lexical.py', binary, root / 'target/verification/lexical.json')
run('evaluate_lexical.py', binary, root / 'target/verification/lexical-existing.json', '--dataset', root / 'fixtures/evaluation/tasks.json', '--require-no-regression')
run('check_v03.py', binary, '--report', root / 'target/verification/v03-cli.json')
run('check_index.py', binary)
run('check_scope.py', binary)
run('evaluate_index_candidates.py', binary, root / 'target/verification/index-candidates.json')
run('check_upstream.py', root / 'target/verification/upstream-local.json')
run('check_package.py', binary)
run('check_git_https.py', binary)
run('check_git_integrity.py', binary)
run('evaluate.py', binary, root / 'target/verification/retrieval.json')
run('evaluate_multi_bundle.py', binary, root / 'target/verification/multi-bundle.json')
run('evaluate_budgets.py', binary, root / 'target/verification/budgets.json')
run('evaluate_budget_strategies.py', binary, root / 'target/verification/budget-strategies.json')
run('evaluate_consumption.py', binary, root / 'target/verification/consumption.json')
run('check_agent_preparation.py', binary)
run('check_agent_evaluation.py', binary)
run('check_topic_comparison.py')
run('check_codex_adapter.py')
run('check_agent_process.py')
package_args = ['--tag', args.tag] if args.tag else []
archive = subprocess.check_output([sys.executable, str(root / 'scripts/package.py'), str(binary), *package_args], text=True).strip()
run('verify_package.py', archive)
