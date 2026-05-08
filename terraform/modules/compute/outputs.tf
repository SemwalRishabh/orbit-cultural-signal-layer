output "ingest_queue_arn"  { value = aws_sqs_queue.ingest.arn }
output "ingest_dlq_name"   { value = aws_sqs_queue.ingest_dlq.name }
output "api_endpoint" {
  value = "${aws_api_gateway_stage.main.invoke_url}/opportunities"
}
