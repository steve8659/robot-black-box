terraform {
  required_version = ">= 1.4.0"
}

variable "vm_host" {
  description = "Verified DNS name or IPv4 address for SSH, or the exact hostname reported by the VPS in on_host mode."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9.-]*$", var.vm_host))
    error_message = "Set vm_host to a DNS name or IPv4 address."
  }
}

variable "connection_mode" {
  description = "Use ssh from a controller or on_host from a shell on the existing VPS."
  type        = string
  default     = "ssh"

  validation {
    condition     = contains(["ssh", "on_host"], var.connection_mode)
    error_message = "Set connection_mode to ssh or on_host."
  }
}

variable "ssh_user" {
  description = "Existing SSH account that can run Docker. Required in ssh mode."
  type        = string
  default     = ""

  validation {
    condition     = var.ssh_user == "" || can(regex("^[a-z_][a-z0-9_-]*$", var.ssh_user))
    error_message = "Set ssh_user to a valid Linux user name."
  }
}

variable "ssh_port" {
  description = "SSH port for the existing VPS."
  type        = number
  default     = 22

  validation {
    condition     = var.ssh_port >= 1 && var.ssh_port <= 65535 && floor(var.ssh_port) == var.ssh_port
    error_message = "Set ssh_port to a whole number between 1 and 65535."
  }
}

variable "git_revision" {
  description = "Full commit ID present in this checkout. The deployment archives this committed revision."
  type        = string

  validation {
    condition     = can(regex("^[a-f0-9]{40}$", var.git_revision))
    error_message = "Set git_revision to a full 40-character Git commit ID."
  }
}

variable "worker_count" {
  description = "Number of simulation worker containers on this VPS."
  type        = number
  default     = 2

  validation {
    condition     = var.worker_count >= 1 && var.worker_count <= 16 && floor(var.worker_count) == var.worker_count
    error_message = "Set worker_count to a whole number between 1 and 16."
  }
}

variable "public_domain" {
  description = "Optional dedicated DNS name for the read-only HTTPS explorer. Leave empty for private access over SSH."
  type        = string
  default     = ""

  validation {
    condition = (
      var.public_domain == "" || (
        length(var.public_domain) <= 253 &&
        can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z][a-z0-9-]*[a-z0-9]$", var.public_domain))
      )
    )
    error_message = "Set public_domain to a lowercase DNS name without a scheme, port, trailing dot, or path."
  }
}

resource "terraform_data" "deployment" {
  triggers_replace = merge({
    host     = var.vm_host
    user     = var.ssh_user
    port     = var.ssh_port
    revision = var.git_revision
    workers  = var.worker_count
    domain   = var.public_domain
  }, var.connection_mode == "on_host" ? { connection_mode = "on_host" } : {})

  lifecycle {
    precondition {
      condition     = var.connection_mode != "ssh" || var.ssh_user != ""
      error_message = "Set ssh_user to the existing deployment account in ssh mode."
    }
  }

  provisioner "local-exec" {
    working_dir = path.module
    command     = "bash ./deploy.sh"
    environment = {
      RBB_CONNECTION_MODE = var.connection_mode
      RBB_VM_HOST         = var.vm_host
      RBB_SSH_USER        = var.ssh_user
      RBB_SSH_PORT        = tostring(var.ssh_port)
      RBB_GIT_REVISION    = var.git_revision
      RBB_WORKER_COUNT    = tostring(var.worker_count)
      RBB_PUBLIC_DOMAIN   = var.public_domain
    }
  }
}

output "access" {
  description = "Explorer endpoint and command for accessing private services."
  value = {
    explorer = var.public_domain != "" ? "https://${var.public_domain}" : (
      var.connection_mode == "on_host" ? "http://127.0.0.1:8000 on the VPS" : "http://127.0.0.1:8000 via SSH tunnel"
    )
    ssh_tunnel = var.connection_mode == "ssh" ? "ssh -N -p ${var.ssh_port} -L 8000:127.0.0.1:8000 -L 9090:127.0.0.1:9090 ${var.ssh_user}@${var.vm_host}" : null
    prometheus = var.connection_mode == "on_host" ? "http://127.0.0.1:9090 on the VPS" : "http://127.0.0.1:9090 via SSH tunnel"
  }
}
