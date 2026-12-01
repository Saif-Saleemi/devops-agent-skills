# example-app infrastructure

Terraform for example-app on AWS. Each folder is a root module:

- `prod/`: the production stack (network, load balancer, orders
  database, buckets, IAM, compute).
- `dev/`: the development stack, built on the shared network module.

Run Terraform from inside one of the folders.
