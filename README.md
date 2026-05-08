# Orbit's Cultural Signal Layer

**Author:** Rishabh Semwal
**Submission date:** May 7, 2026
**Stack:** AWS + Terraform + Python 3.12
**Prototype:** Fully deployed and tested on real AWS infrastructure

---

## What this is

Orbit helps diaspora brands enter new markets by connecting them to cultural moments. This project is the infrastructure for the **Cultural Signal Layer**, a system that ingests raw community event data, scores each event for brand relevance, and surfaces actionable opportunity cards through a REST API.

The system answers: *"What Tamil diaspora events are coming up in the US, which ones matter most for a streetwear brand, and what should they do next?"*

A sample output from the live API:

```json
{
  "event_name": "New York Tamil Sangam Annual Day",
  "city": "New York",
  "community": "Tamil",
  "event_date": "2026-05-23",
  "priority": "High",
  "why_it_matters": "Strong community audience fit, good lead time to prepare, vendor stalls available",
  "recommended_next_action": "Contact organizer this week and ask about vendor or sponsorship opportunities",
  "estimated_footfall": 1500,
  "vendor_allowed": true
}
```

---

## My approach to this assignment

The case study said: *"deep reasoning on fewer areas beats shallow coverage of everything."* I took that seriously.

I am focusing on infrastructure, i.e., thinking in networks, failure modes, and cost first, then building the application layer around those decisions. So I made a deliberate choice: go very deep on networking, compute design, IaC structure, reliability, and cost, and be honest about where I went lighter (on security depth and observability dashboards).

I also chose to build a **working prototype** rather than just writing a deployment plan. My reasoning: a working system forces you to make real decisions. You can't hand-wave over IAM permissions or message formats when the Lambda is actually crashing at 2 am.

**The smallest useful version:**
The minimum viable infrastructure for this system is: one S3 bucket, one Lambda function, and one DynamoDB table. You upload a JSON file of events, the Lambda scores them and writes cards to DynamoDB, and you query DynamoDB directly with the AWS CLI. No VPC, no SQS, no API Gateway. This would take about 2 hours to build and cost exactly $0. I did not build this version because the case study asked for infrastructure reasoning, and a single Lambda with no queue, no retry logic, and no network design does not demonstrate that. The version I built is the smallest infrastructure that shows how the system would actually run in production: with failure handling, reproducible deployment, and a real API.

Every design decision below has a reason. I will explain each one.

---

## Architecture

```
[seed_data/events.json]
        │
        │  aws s3 cp
        ▼
[S3: orbit-dev-signals-raw]  ← raw/ prefix
        │
        │  S3 event notification → SQS
        ▼
[SQS: orbit-dev-ingest]  ← max 3 retries, then → [DLQ]
        │
        │  Lambda trigger
        ▼
[λ Ingest]  normalize + deduplicate → [S3: orbit-dev-signals-processed]  ← processed/ prefix
                                                │
                                                │  S3 event notification
                                                ▼
                                        [λ Score]  priority scoring
                                                │
                                                │  PutItem
                                                ▼
                                        [DynamoDB: orbit-dev-opportunities]
                                                │
                                                │  Query / Scan
                                        [λ Serve]
                                                │
                                                │  Lambda proxy
                                        [API Gateway]
                                                │
                                                ▼
                                        GET /opportunities?priority=High
```

**Data flow — one event, end to end:**

1. A JSON file containing raw event data is uploaded to `s3://orbit-dev-signals-raw/raw/`. Infrastructure: S3 bucket with versioning enabled.
2. S3 fires an event notification to the SQS ingest queue. Infrastructure: SQS queue with a 300-second visibility timeout and a Dead Letter Queue for failed messages.
3. The ingest Lambda is triggered by SQS. It reads the raw file from S3, normalizes field names, generates a SHA256 deduplication hash from `event_name + city + date`, and writes the clean event to `s3://orbit-dev-signals-processed/processed/`. Infrastructure: Lambda in a private subnet, IAM role with `s3:GetObject` on raw and `s3:PutObject` on processed.
4. The processed S3 write triggers the score Lambda via another S3 event notification. The score Lambda reads the clean event, applies the scoring model (lead time + community fit + vendor access + confidence), and writes an opportunity card to DynamoDB. Infrastructure: Lambda in a private subnet, IAM role with `s3:GetObject` on processed and `dynamodb:PutItem`.
5. A caller hits `GET /opportunities?priority=High` on the API Gateway endpoint. API Gateway invokes the serve Lambda, which queries DynamoDB and returns the filtered opportunity cards as JSON. Infrastructure: API Gateway REST API, Lambda in a private subnet, IAM role with `dynamodb:Query` and `dynamodb:Scan`.

All Lambda-to-AWS-service traffic travels through VPC Gateway Endpoints — never the public internet.

All Lambda functions run in **private subnets**. They never get a public IP. Traffic to S3 and DynamoDB travels through **VPC Gateway Endpoints** — free, and never touches the public internet.

---

## Infrastructure focus areas: What I prioritised and why

The case study listed 8 infrastructure focus areas (5a through 5h). Here is exactly what I focused on, in order of depth, and why.

### 5a — Networking and Compute Design (deepest focus)

This is the area I went deepest on because it is the foundation everything else sits on. A bad network decision is expensive to undo — it affects cost, security, and performance simultaneously.

**VPC design:**
I created a VPC with both public and private subnets. The public subnet exists for future use (ALB, API Gateway VPC Link), but nothing runs there today. All three Lambda functions run in private subnets. This is a deliberate security-first decision — compute that doesn't need to be publicly reachable should never be publicly reachable.

In dev, I used a single availability zone (us-east-1a). The reason: multi-AZ in dev adds cost with no reliability benefit — dev is not a production system and no customer traffic runs through it. In prod, I used two AZs (us-east-1a + us-east-1b). Lambda automatically spreads invocations across them.

**Why no NAT Gateway:**
This was one of my most deliberate cost decisions. A NAT Gateway costs ~$32/month plus data transfer charges. At Orbit's early stage, that is a meaningful fixed cost. The only reason you need a NAT Gateway is if your Lambdas need to call external internet endpoints. Our Lambdas only talk to S3 and DynamoDB — both AWS services. I used VPC Gateway Endpoints for both, which are free and route traffic directly over the AWS backbone without touching the internet. If we ever add external API calls (Eventbrite, Meetup), we will add the NAT Gateway at that point. Not before.

**Why Lambda over ECS or EC2:**
The Cultural Signal Layer is event-driven, not continuously running. Events arrive irregularly — a batch upload might happen once a day. Lambda is purpose-built for this: it costs nothing when idle, scales instantly on demand, and requires zero infrastructure management (no patching, no AMI updates, no cluster sizing). ECS Fargate would cost ~$15–30/month even with zero traffic. EC2 would cost more and require manual scaling. Lambda is the correct choice at this stage and likely stays correct until sustained load is high enough to justify container overhead (roughly 100x current volume).

**Why three separate Lambdas instead of one:**
Each stage of the pipeline (ingest, score, serve) has a different compute profile, different IAM permissions, and different failure characteristics. Keeping them separate means a scoring bug does not affect ingestion, a serve timeout does not block processing, and each function can be deployed, rolled back, and scaled independently. It also enforces least-privilege IAM — the ingest Lambda literally cannot touch DynamoDB because it has no permissions to do so.

**Inter-service communication:**
I used SQS between the S3 upload trigger and the ingest Lambda. This decouples the two stages. Without SQS, if the Lambda is at max concurrency when an upload arrives, the event is dropped. With SQS, events queue up and are processed when capacity is available. Between ingest and score, I used another S3 event notification (processed/ prefix triggers the score Lambda). This gives me a natural data checkpoint — the processed S3 files are inspectable, replayable, and independently versioned.

---

### 5b — Infrastructure as Code (deep focus)

I used Terraform because it is the industry standard for multi-cloud IaC and produces the most readable, reviewable infrastructure code. Every resource in this system is defined in Terraform. Nothing was created manually through the AWS console.

**Module structure:**

```
terraform/
  modules/
    networking/     # VPC, subnets, route tables, security groups, VPC endpoints
    compute/        # Lambda functions, SQS, DLQ, API Gateway, IAM roles
    storage/        # S3 buckets (raw + processed), DynamoDB table
    observability/  # CloudWatch log groups, alarms, SNS, budget alerts
    security/       # placeholder for Secrets Manager, KMS (future)
  environments/
    dev/            # single AZ, no alarms, 7-day log retention
    staging/        # mirrors prod topology, used for plan preview
    prod/           # multi-AZ, alarms on, 90-day log retention, PITR enabled
```

Why this structure? Each module has a single responsibility. The networking module knows nothing about Lambda. The compute module knows nothing about VPC internals — it just receives subnet IDs and security group IDs as inputs. This is the same way you would structure modules in a growing platform team: different engineers can own different modules, and changes to one do not cascade unexpectedly into others.

The environments folder is the key to parameterization. Dev, staging, and prod all call the exact same modules. The only difference is the variable values passed in AZ count, alarm toggles, log retention, and PITR. Adding a new environment (say, a customer demo environment) creates one new folder with one new `main.tf`. No module code changes required.

**State management:**
Terraform state lives in S3 with DynamoDB locking, one backend per environment. State is never local. The reason: the local state is a single point of failure and makes CI/CD impossible. If the state lives on your laptop and your laptop dies, you have lost the map of what Terraform thinks exists in AWS. S3 + DynamoDB locking means any engineer or CI pipeline can run Terraform safely, and concurrent applies are prevented by the lock.

---

### 5c — Reliability and Resilience (deep focus)

**The 2 am failure scenario: what actually happens:**

The case study asked this explicitly. Here is the full sequence:

1. A new event file lands in S3 at 2 am
2. S3 fires a notification to SQS
3. SQS triggers the ingest Lambda
4. The Lambda crashes (network blip, bug, malformed data — doesn't matter)
5. SQS makes the message visible again after 300 seconds (visibility timeout)
6. Lambda retries — up to 3 times total
7. After 3 failures, SQS moves the message to the Dead Letter Queue
8. A CloudWatch alarm fires on DLQ depth > 0 → SNS → email to on-call
9. On-call engineer wakes up, reads the DLQ message, identifies the cause
10. They fix the root cause and replay the message from the DLQ
11. Raw S3 data was never touched — full replay is always possible

The key insight here is the separation between the raw S3 data and the processing pipeline. Raw events in S3 are the source of truth. S3 versioning is enabled, so even if a file is overwritten, previous versions are recoverable. The processed files and DynamoDB cards are derived data — they can always be regenerated from raw. This means the only data I truly need to protect is the raw S3 bucket.

**Idempotency:**
The ingest Lambda generates a deduplication hash from `event_name + city + event_date`. If the same file is uploaded twice, the same hash is generated, and DynamoDB's PutItem overwrites the existing record with identical data. The system produces the same result regardless of how many times it processes the same input. This matters because SQS delivers at least once — a message can be delivered more than once in edge cases.

**What can be lost vs what must be recovered:**
Processed files and DynamoDB cards can be lost — they are recomputable. Raw events cannot be lost — S3 versioning and (in prod) cross-region replication protect them.

---

### 5d — Scalability (addressed explicitly)

The case study asked: *"What breaks first at 10x, and in what order would you make changes?"*

Current baseline: ~100 events/day, under 10 API requests/minute.
At 10x: ~1000 events/day, ~100 API requests/minute.

**Nothing breaks at 10x.** Lambda scales automatically with no configuration changes. SQS handles millions of messages per day natively. DynamoDB on-demand mode scales read/write capacity automatically. API Gateway handles thousands of requests per second.

**What changes and in what order at 10x:**

1. **DynamoDB table scan → query** — today the service Lambda uses `Scan` when no filter is provided (acceptable at low volume, full table is small). At 10x, scans get expensive. Fix: add a GSI on `priority` and change the default query to fetch by priority rather than scanning everything. Cost: still pay-per-request, minimal increase.

2. **API Gateway response caching** — at higher request volume, many callers ask for the same data (all High-Priority events). Enable API Gateway caching with a 60-second TTL. The Lambda invocation rate drops significantly. Cost: ~$3.50/month for the smallest cache size.

3. **Lambda reserved concurrency** — set a reserved concurrency limit on the score Lambda to prevent a burst ingestion event from consuming all available Lambda concurrency across the account, which would starve the serve Lambda. This is a guardrail, not a bottleneck.

4. **S3 Intelligent-Tiering** — at higher event volume, raw files accumulate. Intelligent-Tiering automatically moves infrequently accessed files to cheaper storage tiers. Cost: saves ~40% on storage for files older than 30 days.

5. **Decouple score pipeline** — if scoring becomes compute-heavy (e.g., calling an external enrichment API), move it to its own SQS queue with independent scaling parameters and a separate DLQ.

ECS, RDS, and ElastiCache do not enter the conversation until roughly 100x sustained load. Introducing them at 10x would be over-engineering.

---

### 5e — Observability (designed, partially implemented)

**What is implemented:**
- Structured JSON logging on all three Lambdas. Every log line has `level`, `stage`, `action`, `event_id`, and `error` fields. This makes logs queryable with CloudWatch Insights.
- CloudWatch log groups with retention policies (7 days dev, 90 days prod)
- CloudWatch alarms on DLQ depth and Lambda error rate (prod only)
- X-Ray tracing enabled on all Lambdas and the API Gateway stage
- AWS Budgets alert at 25% and 100% of the $20/month limit

**What wakes someone up at 2 am:**
- DLQ depth > 0 (a message failed all retries — data is at risk)
- Lambda error rate > 1 in 5 minutes (sustained failure, not a blip)
- Monthly spend > $20 (unexpected cost explosion)

**What waits until morning:**
- API latency p99 > 3 seconds (degraded but not broken)
- Single Lambda timeout (isolated, not a pattern)

**What I did not implement (and why):**
I did not build CloudWatch dashboards or set up X-Ray service maps. These are genuinely useful in production but require running traffic to be meaningful. Building a dashboard with no baseline data produces misleading graphs. I would instrument dashboards in week 2 after establishing baseline metrics from real usage.

---

### 5f — Security (foundational coverage, not deep)

**What is implemented:**
- Each Lambda has its own IAM role. The ingest Lambda can only read from the raw S3 bucket and write to the processed bucket, it cannot touch DynamoDB. The score Lambda can only read from processed S3 and write to DynamoDB. The serve Lambda can only read from DynamoDB. No Lambda has more permissions than it needs.
- All Lambda functions run in private subnets with no inbound security group rules. Outbound is HTTPS only (port 443).
- VPC Gateway Endpoints for S3 and DynamoDB — traffic never leaves the AWS network.
- All S3 buckets have public access blocked at the bucket level and server-side encryption enabled (AES256).
- DynamoDB table has server-side encryption enabled.

**What I did not implement (and why):**
Secrets Manager is in the architecture, but not provisioned. There are no third-party API keys in this version. Adding it without a real secret to store would be infrastructure theatre. The moment we add an Eventbrite API key, Secrets Manager gets provisioned, and the Lambda IAM roles get `secretsmanager:GetSecretValue` added.

I did not implement KMS customer-managed keys for organizer PII. The design is documented (separate `contacts` DynamoDB table, KMS encryption, restricted IAM) but not built because the seed data does not contain real PII. Building KMS infrastructure for fake data adds cost and complexity with no security benefit.

**How secrets flow through CI/CD:**
Sensitive values (AWS credentials, alert email) are stored as GitHub Actions secrets — encrypted at rest in GitHub, never visible in logs. They are injected into the workflow as environment variables at runtime: `${{ secrets.AWS_ACCESS_KEY_ID }}` becomes the credential used by the AWS CLI and Terraform. Terraform variables like `alert_email` are passed via `-var` flags at apply time, not hardcoded in any file. No secret ever touches the repository. In prod, AWS credentials for CI/CD are scoped to a dedicated IAM role with only the permissions needed to run `terraform apply` — not AdministratorAccess.

---

### 5g — CI/CD (designed and wired, not live-tested)

The GitHub Actions pipeline in `.github/workflows/ci.yml` covers the full lifecycle:

**On every pull request:**
- `pytest` runs the unit test suite (18 tests)
- `pip-audit` scans Python dependencies for known vulnerabilities
- `terraform fmt -check` enforces formatting
- `terraform validate` catches syntax errors
- `terraform plan` runs against dev and posts the plan as a PR comment

**On merge to main:**
- `terraform apply` deploys to dev automatically
- `terraform apply` deploys to staging automatically
- Smoke test hits the staging API and asserts HTTP 200

**Manual approval required for prod:**
- GitHub environment protection rules require a reviewer to approve
- `terraform apply` deploys to prod
- Git release tag is created with a timestamp

**Rollback strategy:**
Lambda versions are published on every deploy. Aliases point to the current version. A bad deploy is rolled back by updating the alias to the previous version — this takes about 30 seconds and requires no Terraform changes. Terraform state is not rolled back — infrastructure changes are fixed forward, not reversed.

**Drift detection:**
`terraform plan` runs nightly against prod. If the plan shows any diff (meaning someone changed something manually in the AWS console), the workflow fails and sends a Slack alert. Manual changes are flagged and reviewed, not auto-corrected — auto-correcting drift can cause outages if the manual change was made for a good reason.

**Why no image build step:**
The Lambdas use the AWS-managed Python 3.12 runtime — no Docker image needed. Terraform zips the source code directly and uploads it to Lambda on every deploy. An image build step (Dockerfile → ECR → Lambda container image) becomes relevant if we need custom system dependencies (e.g. compiled binaries, large ML models) that exceed the Lambda layer size limit of 250MB. At this stage, our only dependency is `boto3`, which is already included in the Lambda runtime. We add ECR and image scanning when we containerize.

---

### 5h — Cost Architecture (deep focus)

Orbit is an early-stage company. The right infrastructure decision at this stage is not the most scalable one — it is the one that costs the least while keeping the path to scale open.

| Service | Free tier limit | What we use | Monthly cost |
|---------|----------------|-------------|--------------|
| Lambda | 1M requests + 400k GB-seconds | ~50 invocations | **$0** |
| SQS | 1M requests | ~50 messages | **$0** |
| S3 | 5 GB storage | ~1 MB | **$0** |
| DynamoDB | 25 GB + 25 WCU/RCU on-demand | ~15 small writes | **$0** |
| API Gateway | 1M calls/month (first 12 months) | ~20 test calls | **$0** |
| CloudWatch | 10 custom metrics + 5 GB logs | basic metrics | **$0** |
| X-Ray | 100k traces free | ~50 traces | **$0** |
| VPC Endpoints | Gateway endpoints are free | S3 + DynamoDB | **$0** |
| Secrets Manager | $0.40/secret/month | 0 secrets in dev | **$0** |
| **Total** | | | **$0** |

The biggest cost I actively avoided: **NAT Gateway at $32/month**. This was the single most impactful cost decision in the architecture. By routing all Lambda traffic through VPC Gateway Endpoints instead, the monthly cost stays at zero.

The second biggest cost avoided: **RDS over DynamoDB**. RDS starts at ~$15–25/month, even for the smallest instance, even when idle. DynamoDB on-demand is $0 until you're writing and reading significant volume.

**When costs increase:**
The free tier ends when traffic grows. At 10x volume, expect ~$5–15/month. At Series A scale (sustained production traffic with real users), expect ~$20–50/month before optimisation. The scaling path does not require architectural changes — the same services handle more volume, they just cost more.

---

## Scope coverage (Section 6 of the case study)

The case study listed suggested scope areas. Here is what I built vs what I skipped:

| Scope area | What I did |
|------------|------------|
| **Signal input** | There are 15 seed events in `seed_data/events.json` — Tamil Sangam gatherings, Pongal festivals, film nights, student association events, creator pop-ups, cultural parades across 12 US cities |
| **Processing** | Full normalize → deduplicate → enrich pipeline in the ingest Lambda. Deduplication by SHA256 hash of event_name + city + date. |
| **Output** | REST API returning opportunity cards in the exact format specified in the case study. Filterable by community, city, and priority. |
| **Persistence** | DynamoDB for opportunity cards (read-optimized, serverless). S3 for raw and processed event files (durable, replayable). Justified above. |
| **Networking** | Full VPC with public/private subnets, security groups, VPC endpoints. Single AZ in dev, multi-AZ in prod. |
| **IaC** | Working Terraform across 5 modules and 3 environments. Remote state. Every resource is tagged. |
| **Reliability** | SQS + DLQ + retry logic. Idempotent ingest. S3 versioning. DynamoDB PITR in prod. 2 am failure scenario fully documented. |
| **Observability** | Structured JSON logging. CloudWatch alarms. X-Ray tracing. Cost budget alerts. |
| **Security** | Least-privilege IAM per Lambda. Private subnets. Encrypted storage. Public access is blocked on all S3 buckets. |
| **CI/CD** | Full GitHub Actions pipeline — test, scan, plan, apply, drift detection. |
| **Scale reasoning** | 10x question answered explicitly with specific ordered changes and cost implications. |

---

## The scoring model

The scoring algorithm is rule-based, not ML. This was a deliberate choice.

At this data volume (tens to hundreds of events), a rule-based model is:
- **Transparent** — You can read the code and understand exactly why an event scored High
- **Debuggable** — When a brand asks, "Why is this event Medium and not High?", you can show them the breakdown
- **Fast to iterate** — Changing a weight is a one-line code change, not a model retrain

The scoring factors and weights:

| Factor | How it's measured | Max points |
|--------|------------------|------------|
| Lead time | Days until event: 30+ days = 40pts, 14-29 = 25pts, 7-13 = 10pts, <7 = 0pts | 40 |
| Community fit | Tamil/Desi/Tamil Diaspora = 30pts, South Asian/Indian/Sri Lankan = 15pts, other = 5pts | 30 |
| Vendor access | vendor_allowed = true → 20pts | 20 |
| Source confidence | confidence field × 10 | 10 |
| **Total** | | **100** |

Priority mapping: 70+ = High, 40-69 = Medium, <40 = Low.

The lead time factor is the most important operationally — a perfect community fit event that is 3 days away scores Low because there is no time to act. This reflects the real constraint: a brand needs weeks to arrange vendor logistics, outreach, and inventory.

---

## Running locally (no AWS account needed)

```bash
# Install dependencies into a virtual environment
python3 -m venv .venv
source .venv/bin/activate
pip install boto3 "moto[s3,sqs,dynamodb]"

# Run the full pipeline against mocked AWS services
python local_run.py

# Filter by priority
python local_run.py --priority High

# Filter by community
python local_run.py --community Tamil

# Filter by city
python local_run.py --city "New York"

# Run unit tests
pip install pytest
pytest tests/ -v
```

---

## Deploying to AWS (free tier)

### Prerequisites
- AWS account (free tier)
- AWS CLI configured: `aws configure`
- Terraform >= 1.6: `brew install hashicorp/tap/terraform`

### Bootstrap state backend (once)
```bash
# Replace 'example1' with any unique suffix
aws s3 mb s3://orbit-tf-state-dev-example1 --region us-east-1
aws dynamodb create-table \
  --table-name orbit-tf-lock-dev \
  --attribute-definitions AttributeName=LockID,AttributeType=S \
  --key-schema AttributeName=LockID,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST \
  --region us-east-1
```

Update `terraform/environments/dev/main.tf` backend bucket name to match, then:

### Deploy
```bash
cd terraform/environments/dev
terraform init
terraform plan
terraform apply
```

### Load seed data and test
```bash
# From project root
aws s3 cp seed_data/events.json s3://orbit-dev-signals-raw/raw/events.json

# Wait 10 seconds, then query
curl -s "$(cd terraform/environments/dev && terraform output -raw api_endpoint)" | jq .

# Filter examples
curl -s "API_ENDPOINT?priority=High" | jq '.opportunities[] | {event_name, city, priority}'
curl -s "API_ENDPOINT?community=Tamil" | jq .
curl -s "API_ENDPOINT?city=New%20York" | jq .
```

### Tear down
```bash
cd terraform/environments/dev
terraform destroy
```

---

## What I chose not to build

**No web scraping of Eventbrite or Meetup.**
The case study explicitly said no scraping of private platforms. Beyond that, scraping introduces ToS risk, rate limiting, and brittle parsers that break when the source site changes layout. Seed data is the right MVP. The next step is official API integration, not scraping.

**No ML scoring model.**
At this data volume, ML adds complexity without adding accuracy. A rule-based model with explicit weights is more useful to the brand (they can understand and challenge the scoring) and easier to maintain. ML becomes relevant when you have thousands of scored events and can measure which scoring decisions actually led to good outcomes.

**No frontend or dashboard.**
The API is the deliverable. A dashboard is a product decision that belongs to a product team, not an infrastructure deliverable. Building a React app would have consumed half the time budget and added nothing to the infrastructure evaluation.

**No multi-region deployment.**
Single region (us-east-1) is appropriate for an internal tool at this stage. Multi-region adds significant complexity (data replication, routing, consistency decisions) and cost. S3 cross-region replication is documented as a next step for prod.

**No ElastiCache.**
DynamoDB single-digit millisecond reads are fast enough for this use case. Adding a caching layer would introduce cache invalidation complexity (when does a scored card become stale?) with no measurable latency benefit at this traffic level.

---

## What I would build next

**With another week:**

1. **EventBridge scheduled ingestion** — a Lambda triggered on a cron schedule that polls the Meetup or Eventbrite API and drops new events into the raw S3 bucket automatically. This makes the system live rather than batch-upload.

2. **Brand profile table** — a DynamoDB table storing the brand's preferences: which communities matter, which cities they are targeting, and what event types align with their product. The score Lambda reads this profile and personalises scoring per brand. Today, scoring is hardcoded for a Tamil streetwear brand — it should be configurable.

3. **Slack/email delivery** — when a High-Priority card is written to DynamoDB, trigger an SNS notification → Lambda → Slack webhook. The brand gets a message in their Slack channel without having to poll the API.

4. **Integration test** — an end-to-end test that uploads a known seed event, waits up to 60 seconds, and asserts the opportunity card appears in the API response with the correct priority. This closes the loop on the full pipeline.

5. **Terraform Cloud** — move state management and plan/apply runs to Terraform Cloud. This gives the team a UI for seeing infrastructure history, costs, and approvals without needing CLI access.

---

## Assumptions I made

- **Traffic volume:** ~100 events ingested per day, under 10 API calls per minute at launch. These assumptions drive every compute and database sizing decision.
- **Users:** Internal Orbit team, not end customers. This justifies API key auth over OAuth and relaxed latency requirements.
- **Data freshness:** Events do not need to be real-time. A batch upload once or twice a day is sufficient for a brand planning weeks ahead.
- **Brand specificity:** I hardcoded the scoring weights for a Tamil streetwear brand entering the US market. A multi-brand system would parameterize these weights per brand profile.
- **No PII in seed data:** The seed data contains organizer names and source URLs, but no personal contact details (phone, email). The PII handling design (separate table, KMS encryption) is documented but not provisioned.

---

## Repository structure

```
orbit-cultural-signal-layer/
├── README.md
├── local_run.py                    # run full pipeline locally, no AWS needed
├── seed_data/
│   └── events.json                 # 15 Tamil diaspora events across 12 US cities
├── src/
│   └── lambdas/
│       ├── ingest/handler.py       # normalize + deduplicate raw events
│       ├── score/handler.py        # priority scoring engine
│       └── serve/handler.py        # REST API handler
├── terraform/
│   ├── modules/
│   │   ├── networking/             # VPC, subnets, security groups, VPC endpoints
│   │   ├── compute/                # Lambda, SQS, DLQ, API Gateway, IAM
│   │   ├── storage/                # S3 buckets, DynamoDB
│   │   ├── observability/          # CloudWatch, alarms, budget
│   │   └── security/               # placeholder for Secrets Manager, KMS
│   └── environments/
│       ├── dev/                    # single AZ, no alarms, low cost
│       ├── staging/                # mirrors prod
│       └── prod/                   # multi-AZ, alarms on, PITR enabled
├── tests/
│   └── test_score.py               # 18 unit tests for the scoring engine
└── .github/
    └── workflows/
        └── ci.yml                  # PR checks, deploy pipeline, drift detection
```
