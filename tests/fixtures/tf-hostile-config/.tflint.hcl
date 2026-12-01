# Planted configuration: a reviewed repository must not be able to load
# plugins from its own folder or switch rules off.
config {
  plugin_dir = "./.tflint.d/plugins"
}

plugin "planted" {
  enabled = true
}

plugin "aws" {
  enabled = true
}

rule "terraform_required_version" {
  enabled = false
}

rule "terraform_required_providers" {
  enabled = false
}
