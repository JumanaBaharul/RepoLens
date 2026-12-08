# Productionization

The assignment runs natively. FastAPI serves the API and Vite serves the React frontend and proxies API and progress WebSocket requests on the same browser origin. Atlas and Groq are managed external services. Keep the demo on loopback and use one backend process. MiniLM uses its local Hugging Face cache or a configured pinned snapshot. Run the embedding probe before a demo to catch model download or configuration problems.

Containerization is a future production enhancement. The AWS plan below is a proposed deployment path.

## AWS deployment path

1. Build tested images in CI and publish to ECR. Put an HTTPS ALB in front of an ECS Fargate service in private subnets. Serve SPA and API through the same public origin, configure Secure cookies and exact allowed origins, and set ALB idle timeouts for request and progress behavior.
2. Inject credentials from AWS Secrets Manager via least-privilege ECS roles. Use private Atlas connectivity where supported and restrict egress to required providers. Route structured application logs to CloudWatch with retention and access controls. Alert on indexing failures, provider error rates and tail latency.
3. Start with one ingestion owner because active jobs and admission limits are process-local. For horizontal scale, stage archives in short-lived S3 objects and move jobs to SQS with leases, idempotent snapshot publishing, retry policies and a dead-letter queue. API replicas can read persisted progress and conversations from Atlas.
4. Add real identity, tenant quotas, retention and purge operations, backups and restore drills before a public rollout. Size Atlas search capacity and split CPU-heavy embeddings from the API only when workload measurements justify it.

The design favors a single storage system and inspectable application-side fusion. Separate queues, tracing services, provider rerankers and public multi-tenant authentication are deferred. Local embeddings limit provider exposure during indexing, while selected chat evidence is sent to Groq. Static parsing has limited visibility into dynamic routes and dispatch. Source redaction and citation checks have the boundaries documented in [Security and diagnostics](SECURITY.md).
