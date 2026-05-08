variable "environment" {
  type = string
}

variable "ingest_queue_arn" {
  type = string
}

variable "tags" {
  type    = map(string)
  default = {}
}
