output "raw_bucket_arn"        { value = aws_s3_bucket.raw.arn }
output "raw_bucket_name"       { value = aws_s3_bucket.raw.id }
output "processed_bucket_arn"  { value = aws_s3_bucket.processed.arn }
output "processed_bucket_id"   { value = aws_s3_bucket.processed.id }
output "processed_bucket_name" { value = aws_s3_bucket.processed.id }
output "dynamodb_table_name"   { value = aws_dynamodb_table.opportunities.name }
output "dynamodb_table_arn"    { value = aws_dynamodb_table.opportunities.arn }
