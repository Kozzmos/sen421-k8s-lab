<#
  Creates the cluster, builds the images and deploys the application.

  .\cluster\setup.ps1                         # kind cluster (1 control-plane + 2 workers)
  .\cluster\setup.ps1 -Cluster docker-desktop # Docker Desktop's built-in Kubernetes
#>
param(
    [ValidateSet("kind", "docker-desktop")] [string] $Cluster = "kind",
    [string] $Name = "k8s-lab",
    [string] $MetricsServerVersion = "v0.7.2"
)

$root = Split-Path $PSScriptRoot -Parent

function Run {
    param([string] $Exe, [string[]] $ArgList)
    Write-Host ">> $Exe $($ArgList -join ' ')" -ForegroundColor Cyan
    & $Exe @ArgList
    if ($LASTEXITCODE -ne 0) { throw "$Exe failed with exit code $LASTEXITCODE" }
}

# 1. Cluster
if ($Cluster -eq "kind") {
    $existing = (& kind get clusters 2>$null) -split "`n" | ForEach-Object { $_.Trim() }
    if ($existing -notcontains $Name) {
        Run kind @("create", "cluster", "--name", $Name, "--config", "$root\cluster\kind-config.yaml")
    } else {
        Write-Host "kind cluster '$Name' already exists"
    }
    Run kubectl @("config", "use-context", "kind-$Name")
} else {
    Run kubectl @("config", "use-context", "docker-desktop")
}

# 2. Images (two versions for the rolling update experiment)
Run docker @("build", "-t", "cloudproj/api:1.0", "--build-arg", "APP_VERSION=1.0", "$root\app\api")
Run docker @("build", "-t", "cloudproj/api:2.0", "--build-arg", "APP_VERSION=2.0", "$root\app\api")
Run docker @("build", "-t", "cloudproj/observer:1.0", "$root\app\observer")
Run docker @("build", "-t", "cloudproj/frontend:1.0", "$root\app\frontend")
if ($Cluster -eq "kind") {
    Run kind @("load", "docker-image", "cloudproj/api:1.0", "cloudproj/api:2.0",
               "cloudproj/observer:1.0", "cloudproj/frontend:1.0", "--name", $Name)
}

# 3. metrics-server (needed by the HPA); local kubelets use self-signed certs
Run kubectl @("apply", "-f", "https://github.com/kubernetes-sigs/metrics-server/releases/download/$MetricsServerVersion/components.yaml")
$msArgs = & kubectl -n kube-system get deployment metrics-server -o "jsonpath={.spec.template.spec.containers[0].args}"
if ($msArgs -notmatch "kubelet-insecure-tls") {
    Run kubectl @("-n", "kube-system", "patch", "deployment", "metrics-server", "--type=json",
                  "--patch-file", "$root\k8s\extras\metrics-server-insecure-tls.json")
}

# 4. Application
Run kubectl @("apply", "-f", "$root\k8s")
& kubectl -n k8s-lab delete configmap frontend-config --ignore-not-found | Out-Null  # from the first version
# Same image tags are rebuilt in place, so restart to pick up new builds.
Run kubectl @("-n", "k8s-lab", "rollout", "restart", "deployment/observer", "deployment/frontend")
foreach ($d in "redis", "api", "observer", "frontend") {
    Run kubectl @("-n", "k8s-lab", "rollout", "status", "deployment/$d", "--timeout=300s")
}
Run kubectl @("-n", "kube-system", "rollout", "status", "deployment/metrics-server", "--timeout=300s")

# 5. Smoke test
Start-Sleep -Seconds 2
try {
    $r = Invoke-RestMethod -Uri "http://127.0.0.1:30080/api/hit" -TimeoutSec 5
    Write-Host "OK: version $($r.version) answered from $($r.pod) (count=$($r.count))" -ForegroundColor Green
    $s = Invoke-RestMethod -Uri "http://127.0.0.1:30080/cluster/state" -TimeoutSec 10
    Write-Host "OK: observer sees $($s.nodes.Count) nodes and $($s.pods.Count) pods" -ForegroundColor Green
    Write-Host "Open http://127.0.0.1:30080 in a browser."
} catch {
    Write-Warning "App deployed but http://localhost:30080 did not answer yet: $_"
}
