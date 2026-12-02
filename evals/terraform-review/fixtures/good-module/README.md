# example-app infrastructure

Terraform for the example-app production stack on AWS: network across two
availability zones, a public HTTPS load balancer, app instances in private
subnets, the orders database and the order-reports bucket. State lives in
the shared S3 backend.
