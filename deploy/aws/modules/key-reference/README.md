# Existing KMS key references

Pass a map from purpose to key ARN and use the AWS provider for the Region
that will consume those keys. The lookup checks that each supplied ARN
identifies an enabled customer-managed symmetric encryption key in that
Region and partition. The identity running OpenTofu needs
`kms:DescribeKey` on each key. This module reads key metadata. The key
owner controls policy, grants, rotation and deletion.
