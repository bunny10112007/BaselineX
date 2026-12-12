export interface LineCitation {
  file_path: string;
  start_line: number;
  end_line: number;
  finding: string;
}

export interface ParityCheckResult {
  baseline_exit_code: number;
  modernized_exit_code: number;
  baseline_stdout: string;
  modernized_stdout: string;
  stdout_exact_match: boolean;
  tests_passed: boolean;
  parity_verified: boolean;
  runner_backend: "local_sandbox" | "gcp_cloud_build" | "local_isolated_subprocess" | "remote_isolated_runner" | "onlinecompiler_public_python";
  verification_scope?: "executable" | "sqlite_projection" | "structural_only";
  test_output?: string;
  runner_revision?: string | null;
  baseline_duration_ms?: number;
  modernized_duration_ms?: number;
  baseline_peak_kb?: number;
  modernized_peak_kb?: number;
  fuzz_summary?: FuzzSummary | null;
}

export interface FuzzMismatch {
  function_name: string;
  inputs_repr: string;
  legacy_output: string;
  modernized_output: string;
}

export interface FuzzSummary {
  fuzz_cases_run: number;
  fuzz_cases_passed: number;
  fuzz_mismatches: FuzzMismatch[];
}

export interface TraceEvent {
  line_no: number;
  function_name: string;
  event_type: "call" | "line" | "return" | "exception";
  locals_snapshot: Record<string, string>;
}

export interface TraceDivergence {
  step_index: number;
  function_name: string;
  baseline_line: number;
  modernized_line: number;
  baseline_locals: Record<string, string>;
  modernized_locals: Record<string, string>;
  reason: string;
}

export interface ExecutionTraceSummary {
  baseline_events: TraceEvent[];
  modernized_events: TraceEvent[];
  first_divergence: TraceDivergence | null;
  attempt_1_divergence?: TraceDivergence | null;
  truncated: boolean;
}

export interface SecurityFinding {
  category: "secret_redacted" | "dangerous_sink";
  severity: "HIGH" | "MEDIUM";
  line: number;
  file_path: string;
  rule_id: string;
  message: string;
}

export interface QualityScorecard {
  before_complexity: number;
  after_complexity: number;
  complexity_delta_pct: number;
  before_type_coverage_pct: number;
  after_type_coverage_pct: number;
  before_maintainability: number;
  after_maintainability: number;
}

export interface PolicyConfig {
  max_complexity_increase_pct: number;
  min_maintainability_score: number;
  min_type_coverage_pct: number;
  block_high_severity_sinks: boolean;
  require_zero_leaked_secrets: boolean;
}

export interface PolicyViolation {
  rule: string;
  severity: "BLOCKING" | "WARNING";
  message: string;
  actual: string;
  threshold: string;
}

export interface PolicyEvaluation {
  passed: boolean;
  policy: PolicyConfig;
  violations: PolicyViolation[];
}

export interface ParityAttempt {
  attempt_number: number;
  parity_verified: boolean;
  stdout_diff: string;
  pytest_output: string;
  self_heal_reason: string;
}

export type VerificationScope =
  | "independent_callable_cases"
  | "stdout_only"
  | "sqlite_projection"
  | "structural_only";

export type ReceiptOutcome = "pass" | "fail" | "insufficient" | "unavailable";

export interface VerificationReceipt {
  schema_version: 1;
  receipt_id: string;
  run_id: string;
  org_id: string;
  workspace_id: string;
  file_path: string;
  repo_full_name?: string | null;
  base_commit_sha?: string | null;
  source_sha256: string;
  display_candidate_sha256: string;
  candidate_sha256: string;
  tests_sha256?: string | null;
  baseline_snapshot_sha256?: string | null;
  candidate_snapshot_sha256?: string | null;
  runtime: string;
  verification_scope: VerificationScope;
  outcome: ReceiptOutcome;
  cases_run: number;
  cases_passed: number;
  policy_passed: boolean;
  runner_revision?: string | null;
  created_at: string;
}

export interface GitHubConnectionStatus {
  connected: boolean;
  login: string | null;
}

export interface ReadinessStatus {
  key_mode: "operator_provided" | "byo_request_key" | "offline_mode";
  key_mode_label: "Operator-provided AI key" | "BYO request key" | "Offline mode";
  provider: string;
  model: string;
  ai_configured: boolean;
  offline_mode: boolean;
  runner_ready: boolean;
  dedicated_runner_configured: boolean;
  public_compiler_configured: boolean;
  warnings: string[];
}

export interface ModernizationReport {
  run_id: string;
  org_id?: string;
  workspace_id?: string;
  actor?: string;
  file_path: string;
  target_runtime: string;
  module_summary: string;
  valid_citations: LineCitation[];
  rejected_citations: string[];
  unified_diff: string;
  modernized_code: string;
  characterization_tests: string;
  migration_notes: string[];
  parity: ParityCheckResult;
  attempts: ParityAttempt[];
  duration_ms?: number;
  secrets_redacted_count?: number;
  security_findings?: SecurityFinding[];
  quality_scorecard?: QualityScorecard | null;
  golden_test_filename?: string;
  golden_test_code?: string;
  execution_trace?: ExecutionTraceSummary | null;
  policy_evaluation?: PolicyEvaluation | null;
  gcp_sync_status: string;
  status: "VERIFIED_PARITY" | "PARITY_FAILED" | "CITATION_ERROR";
  receipt_id?: string | null;
  runtime?: string | null;
  verification_scope?: VerificationScope | null;
  outcome?: ReceiptOutcome | null;
  cases_run?: number | null;
  cases_passed?: number | null;
  runner_revision?: string | null;
  source_sha256?: string | null;
  display_candidate_sha256?: string | null;
  candidate_sha256?: string | null;
  runtime_scope?: "executable" | "sqlite_projection" | "structural_only";
}

export interface AuditRunEntry {
  run_id: string;
  org_id?: string;
  workspace_id?: string;
  actor?: string;
  file_path: string;
  target_runtime: string;
  status: string;
  parity_verified: boolean;
  attempts_used: number;
  valid_citation_count: number;
  rejected_citation_count: number;
  duration_ms: number;
  gcs_diff_uri: string;
  unified_diff: string;
  gcp_sync_status: string;
  created_at: string;
}

export interface AuditRunsResponse {
  runs: AuditRunEntry[];
  storage_backend: string;
  gcp_configured: boolean;
}

export interface AuditMetricsResponse {
  total_runs: number;
  parity_pass_rate: number;
  citation_accuracy_rate: number;
  regressions_caught_and_healed: number;
  avg_latency_ms: number;
  storage_backend: string;
  gcp_configured: boolean;
}

export interface ApplyPatchResponse {
  applied_path: string;
  backup_path: string | null;
  bytes_written: number;
}

export interface RepoFileEntry {
  relative_path: string;
  language: "python" | "javascript" | "java" | "csharp";
  line_count: number;
  imports: string[];
  dependencies: string[];
  risk_score: number;
  risk_findings: string[];
  modernization_order: number;
  source_code: string;
}

export interface DependencyEdge {
  source: string;
  target: string;
}

export interface RepoScanResponse {
  repo_id: string;
  total_files: number;
  files: RepoFileEntry[];
  dependency_edges: DependencyEdge[];
  truncated?: boolean;
  skipped_files?: number;
}

export type BatchNodeStatus =
  | "queued"
  | "verifying"
  | "VERIFIED_PARITY"
  | "SELF_HEALED"
  | "PARITY_FAILED";

export interface BatchProgressSummary {
  state: "idle" | "running" | "paused" | "finished" | "stopped" | "error";
  verifiedCount: number;
  failedCount: number;
  totalFiles: number;
  activeFile?: string;
  pausedOn?: string;
  errorMessage?: string;
}

export interface PrMarkdownExport {
  title: string;
  markdown: string;
  patch: string;
  golden_test_filename?: string;
  golden_test_code?: string;
}

export interface GitHubPrResult {
  pr_url: string;
  branch_name: string;
  pr_number: number;
}

export interface ShadowWrapperBundle {
  filename: string;
  wrapper_code: string;
  language: "python" | "javascript";
}

export interface BlastRadiusModule {
  relative_path: string;
  fan_in: number;
  risk_score: number;
  blast_radius_score: number;
  line_count: number;
}

export interface RoiEstimateResponse {
  estimated_manual_hours_saved: number;
  estimated_engineering_cost_saved_usd: number;
  hourly_rate_usd: number;
  projected_compute_delta_pct: number;
  top_blast_radius_modules: BlastRadiusModule[];
  total_files_analyzed: number;
  total_loc_analyzed: number;
  telemetry_runs_sampled: number;
  source: "repo_scan" | "audit_history" | "combined";
}

export interface GitHubPrCheckFileInput {
  filename: string;
  source_code: string;
  baseline_source?: string | null;
  target_runtime?: string | null;
}

export interface GitHubPrCheckRequest {
  repo_full_name: string;
  pr_number: number;
  head_sha?: string;
  base_ref?: string;
  head_ref?: string;
  policy_yaml?: string;
  files?: GitHubPrCheckFileInput[];
}

export interface PrPolicyViolationSummary {
  file_path: string;
  rule: string;
  severity: "BLOCKING" | "WARNING";
  message: string;
  actual: string;
  threshold: string;
}

export interface PrFileCheckResult {
  file_path: string;
  target_runtime: string;
  run_id: string;
  receipt_id?: string | null;
  status: "VERIFIED_PARITY" | "PARITY_FAILED" | "CITATION_ERROR" | "ERROR";
  parity_verified: boolean;
  policy_passed: boolean;
  passed: boolean;
  violations: PolicyViolation[];
  gcp_sync_status: string;
  detail: string;
}

export type CheckRunPublishStatus =
  | "published"
  | "skipped_no_token"
  | "skipped_missing_sha"
  | "blocked_unverified"
  | "failed";

export interface GitHubPrCheckSummary {
  repo: string;
  pr_number: number;
  head_sha: string;
  base_ref: string;
  head_ref: string;
  installation_id?: number | null;
  org_id: string;
  workspace_id: string;
  actor: string;
  checked_files: number;
  passed_count: number;
  failed_count: number;
  policy_violations: PrPolicyViolationSummary[];
  results: PrFileCheckResult[];
  skipped_files: string[];
  truncated: boolean;
  status: "PASSED" | "FAILED" | "NO_SUPPORTED_FILES";
  check_run_status: CheckRunPublishStatus;
  check_run_conclusion?: "success" | "failure" | null;
  check_run_url: string;
  check_run_id?: number | null;
  check_run_detail: string;
}

export interface WorkspaceUsageEntry {
  org_id: string;
  workspace_id: string;
  period: string;
  verified_modules: number;
  parity_runs: number;
  pr_checks: number;
  updated_at: string;
}

export interface UsageSummaryResponse {
  org_id: string;
  workspace_id: string | null;
  period: string;
  verified_modules: number;
  parity_runs: number;
  pr_checks: number;
  monthly_module_quota: number | null;
  remaining_modules: number | null;
  quota_exceeded: boolean;
  unlimited: boolean;
  updated_at: string;
  workspaces: WorkspaceUsageEntry[];
}

export type SecurityPatchEcosystem = "npm" | "PyPI" | "Packagist" | "Maven";
export type SecuritySeverity = "CRITICAL" | "HIGH" | "MODERATE" | "LOW";

export interface AdvisoryVulnerability {
  advisory_id: string;
  aliases: string[];
  ecosystem: SecurityPatchEcosystem;
  package_name: string;
  current_version: string;
  fixed_version: string | null;
  severity: SecuritySeverity;
  summary: string;
  cache_hit: boolean;
  source: "osv_live" | "sqlite_cache" | "offline_catalog";
}

export interface ManifestPatchResult {
  manifest_path: string;
  ecosystem: SecurityPatchEcosystem;
  dependencies_scanned: number;
  vulnerabilities: AdvisoryVulnerability[];
  severity_counts: Record<string, number>;
  original_content: string;
  patched_content: string;
  unified_diff: string;
  patched_count: number;
}

export interface CodeSinkFix {
  file_path: string;
  rule_id: string;
  attack_class: string;
  severity: SecuritySeverity;
  line: number;
  description: string;
}

export interface CodePatchResult {
  file_path: string;
  language: string;
  findings: CodeSinkFix[];
  original_content: string;
  patched_content: string;
  unified_diff: string;
  parity_verified: boolean | null;
  parity_status: string;
  run_id: string | null;
}

export interface SecurityScanResponse {
  org_id: string;
  workspace_id: string;
  actor: string;
  scanned_files: number;
  dependencies_count: number;
  vulnerabilities_count: number;
  code_sinks_count: number;
  severity_counts: Record<string, number>;
  cache_hits: number;
  offline_fallback: boolean;
  manifest_results: ManifestPatchResult[];
  code_results: CodePatchResult[];
  combined_diff: string;
}

export interface SecurityAutoPatchResponse {
  org_id: string;
  workspace_id: string;
  actor: string;
  scanned_files: number;
  dependencies_count: number;
  vulnerabilities_count: number;
  patched_dependencies_count: number;
  code_fixes_count: number;
  verified_code_files: number;
  failed_code_files: number;
  severity_counts: Record<string, number>;
  cache_hits: number;
  offline_fallback: boolean;
  manifest_results: ManifestPatchResult[];
  code_results: CodePatchResult[];
  patched_files: Record<string, string>;
  combined_diff: string;
}

export type GitHubAutoPatchPrStatus =
  | "opened"
  | "dry_run"
  | "skipped_no_token"
  | "no_patches_needed";

export interface GitHubAutoPatchPrRequest {
  repo: string;
  base_branch: string;
  target_paths?: string[];
  dry_run: boolean;
  verify_parity?: boolean;
  use_cache?: boolean;
}

export interface GitHubAutoPatchPrResponse {
  status: GitHubAutoPatchPrStatus;
  repo: string;
  base_branch: string;
  branch_name: string;
  base_sha: string;
  pr_url: string;
  pr_number?: number | null;
  org_id: string;
  workspace_id: string;
  actor: string;
  scanned_files: number;
  dependencies_count: number;
  vulnerabilities_count: number;
  patched_cve_count: number;
  code_fixes_count: number;
  verified_code_files: number;
  failed_code_files: number;
  severity_counts: Record<string, number>;
  patched_files: Record<string, string>;
  combined_diff: string;
  pr_markdown: string;
  detail: string;
}
