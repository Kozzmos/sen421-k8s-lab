<#
  Removes everything created by setup.ps1.

  .\cluster\teardown.ps1                          # deletes the whole kind cluster
  .\cluster\teardown.ps1 -Cluster docker-desktop  # deletes only the k8s-lab namespace
#>
param(
    [ValidateSet("kind", "docker-desktop")] [string] $Cluster = "kind",
    [string] $Name = "k8s-lab"
)

if ($Cluster -eq "kind") {
    & kind delete cluster --name $Name
} else {
    & kubectl --context docker-desktop delete namespace k8s-lab --ignore-not-found
}
