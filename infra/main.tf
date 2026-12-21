terraform {
  required_version = ">= 1.4.0"
}

variable "vm_host" {
  description = "DNS name or IPv4 address of an existing Ubuntu VPS whose SSH host key you have verified."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9.-]*$", var.vm_host))
    error_message = "Set vm_host to a DNS name or IPv4 address."
  }
}

variable "ssh_user" {
  description = "Existing SSH account that can run Docker on the VPS."
  type        = string

  validation {
    condition     = can(regex("^[a-z_][a-z0-9_-]*$", var.ssh_user))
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
  triggers_replace = {
    host     = var.vm_host
    user     = var.ssh_user
    port     = var.ssh_port
    revision = var.git_revision
    workers  = var.worker_count
    domain   = var.public_domain
  }

  provisioner "local-exec" {
    working_dir = path.module
    command     = "bash ./deploy.sh"
    environment = {
      RBB_VM_HOST       = var.vm_host
      RBB_SSH_USER      = var.ssh_user
      RBB_SSH_PORT      = tostring(var.ssh_port)
      RBB_GIT_REVISION  = var.git_revision
      RBB_WORKER_COUNT  = tostring(var.worker_count)
      RBB_PUBLIC_DOMAIN = var.public_domain
    }
  }
}

output "access" {
  description = "Explorer endpoint and command for accessing private services."
  value = {
    explorer   = var.public_domain == "" ? "http://127.0.0.1:8000 via SSH tunnel" : "https://${var.public_domain}"
    ssh_tunnel = "ssh -N -p ${var.ssh_port} -L 8000:127.0.0.1:8000 -L 9090:127.0.0.1:9090 ${var.ssh_user}@${var.vm_host}"
    prometheus = "http://127.0.0.1:9090 via SSH tunnel"
  }
}
