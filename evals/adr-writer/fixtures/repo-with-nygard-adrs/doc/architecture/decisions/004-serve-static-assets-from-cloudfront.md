# 4. Serve static assets from CloudFront

Date: 2026-04-14

## Status

Accepted

## Context

Images, style sheets and scripts are served by the application servers,
which adds load during sales. We looked at keeping them on the
application servers, serving them from an S3 bucket directly, and putting
Amazon CloudFront in front of an S3 bucket. The drivers were lower load
on the application servers, faster pages for customers far from the
region, and no public bucket.

## Decision

We will store static assets in a private S3 bucket and serve them through
CloudFront with origin access control, because it takes the load off the
application servers, caches near customers and keeps the bucket private.

## Consequences

Pages load faster and the application servers only handle dynamic
requests.

A deploy now has to upload new assets and invalidate the cache, and a
mistake there can serve stale files.
