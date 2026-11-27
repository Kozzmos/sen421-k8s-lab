# SEN421 – Konu 8: Kubernetes ile Container Orchestration

**K8s Resilience Lab**: çok container'lı bir uygulama (nginx + canlı pano → Python API →
Redis) yerel bir Kubernetes kümesine kurulur; **self-healing**, **rolling update** ve
**yatay ölçekleme (HPA)** hem panodan canlı izlenir hem scriptlerle ölçülür ve
alternatifler karşılaştırılır. Bulut hesabı gerekmez.

- Pano: http://127.0.0.1:30080 — node'lar, pod'lar (canlı/ölü), trafik, olaylar, demo düğmeleri
- Kavramların Türkçe anlatımı: [docs/KAVRAMLAR.md](docs/KAVRAMLAR.md)

## Mimari

```
 tarayıcı / ölçüm scripti
          │  http://127.0.0.1:30080 (NodePort)
          ▼
 ┌─────────────────── kind kümesi (1 control-plane + 2 worker) ───────────────────┐
 │  Service frontend (NodePort 30080)                                              │
 │     └─ Deployment frontend ×2  (nginx + pano; /api/* → api, /cluster/* → observer)│
 │  Service observer (ClusterIP)                                                   │
 │     └─ Deployment observer ×1  (control-plane'de; K8s API'yi RBAC ile okur)    │
 │  Service api (ClusterIP)                                                        │
 │     └─ Deployment api ×3       (Flask+gunicorn, probes, preStop, HPA hedefi)   │
 │  Service redis (ClusterIP)                                                      │
 │     └─ Deployment redis ×1     (paylaşılan sayaç)                              │
 │  metrics-server  →  HorizontalPodAutoscaler (sadece HPA deneyinde)              │
 └─────────────────────────────────────────────────────────────────────────────────┘
```

Raporda bunu draw.io ile **kendin** çizmelisin (yönerge şartı).

## Klasörler

| Yol | İçerik |
|---|---|
| `app/api/` | API kodu ve Dockerfile (`APP_VERSION` build-arg ile 1.0 / 2.0) |
| `app/observer/` | Kubernetes API'den canlı durumu okuyan ve demo eylemlerini yapan servis |
| `app/frontend/` | Pano (HTML/CSS/JS) + nginx reverse proxy |
| `k8s/` | Namespace, Redis, API, observer (+RBAC), frontend manifestleri |
| `docs/` | Kavram rehberi, diyagram rehberi |
| `report/` | IEEE formatında LaTeX rapor |
| `k8s/extras/` | HPA, NetworkPolicy (opsiyonel), metrics-server yaması |
| `cluster/` | kind config, `setup.ps1`, `teardown.ps1` |
| `scripts/` | Deney scriptleri (`exp_*.py`), `analyze.py` |
| `results/` | Deneylerin yazdığı CSV'ler, `summary.md`, `plots/` |

## Kurulum

Gerekenler: Docker Desktop (çalışır durumda), kubectl, Python 3.10+, kind.

```powershell
winget install Kubernetes.kind      # bir kez
.\cluster\setup.ps1                 # küme + imajlar + metrics-server + uygulama
```

> `winget` kurulumundan sonra terminali **kapatıp yeniden aç** (PATH yenilenir).
> PowerShell ".ps1 çalıştırılamıyor" derse:
> `powershell -ExecutionPolicy Bypass -File .\cluster\setup.ps1`

Sonra tarayıcıda http://127.0.0.1:30080 — pano node'ları, pod'ları ve hangi pod/versiyonun
cevap verdiğini gösterir (demo ve ekran görüntüsü için uygun).

Alternatif: Docker Desktop → Settings → Kubernetes → Enable, sonra
`.\cluster\setup.ps1 -Cluster docker-desktop` (tek node olduğu için node-failure testi yapılamaz).

## Deneyler

Her komut sonuçları `results/*.csv` dosyasına **ekler**; her ölçüm en az 3 kez tekrarlanır.

```powershell
# 1) Self-healing
python scripts/exp_selfheal.py --mode pod --runs 5          # pod silme
python scripts/exp_selfheal.py --mode container --runs 5    # liveness hatası → container restart
python scripts/exp_selfheal.py --mode node --runs 3 --toleration 30   # worker node durdurma
python scripts/exp_selfheal.py --mode node --runs 3 --toleration 300  # K8s varsayılanı ile karşılaştır
python scripts/exp_selfheal.py --mode node --runs 3 --include-redis-node  # Redis'li node: tek hata noktası testi

# 2) Rolling update (sürekli 20 istek/sn trafik altında 1.0 ↔ 2.0)
python scripts/exp_rolling.py --variant rolling  --runs 5   # probe + preStop, maxSurge=1
python scripts/exp_rolling.py --variant noprobe  --runs 5   # probe'suz
python scripts/exp_rolling.py --variant recreate --runs 5   # Recreate stratejisi
python scripts/exp_rolling.py --variant fast     --runs 5   # maxSurge=100%

# 3) HPA (sabit hızda CPU yükü: 8 istek/sn × 50 ms ≈ 0.4 çekirdek; iki farklı eşik)
python scripts/exp_hpa.py --cpu-target 50 --runs 3
python scripts/exp_hpa.py --cpu-target 80 --runs 3

# Özet tablo + grafikler
pip install -r scripts/requirements-analysis.txt
python scripts/analyze.py
```

### Ne ölçülüyor?

| Deney | Metrikler |
|---|---|
| Self-healing | tespit süresi, yeni pod/restart süresi, toplam toparlanma süresi, istemcinin gördüğü hata sayısı/oranı |
| Rolling update | rollout süresi, başarısız istek sayısı, p95/max gecikme, iki versiyonun aynı anda sunulduğu süre |
| HPA | ilk ölçek kararı süresi, tepe replika sayısına ulaşma süresi, yük bitince geri küçülme süresi, p95 gecikme (ilk 30 sn vs son 30 sn) |

### Ana soru: Kubernetes'in gördüğü ve kullanıcının yaşadığı

Her deney iki görünümü aynı zaman ekseninde kaydeder:
- **Kubernetes görünümü:** Deployment'ın kendi raporladığı `readyReplicas`, 0.5 sn'de bir
  ("sağlıklı" = `readyReplicas >= replicas`).
- **İstemci görünümü:** Frontend üzerinden gönderilen her istek.

| Sütun | Anlamı |
|---|---|
| `k8s_ok_s` | Kubernetes'in olayı "bitti" saydığı an (toparlanma / rollout tamamlandı) |
| `client_disrupted_s` | İstemcinin son hata aldığı an (0 = hiç hata yok) |
| `gap_s` | `client_disrupted_s − k8s_ok_s`. > 0: Kubernetes "bitti" dedikten sonra da hata var. < 0: kullanıcı Kubernetes'ten önce düzeldi |
| `fp_errors`, `fp_share` | Kubernetes "tüm kopyalar hazır" derken başarısız olan istekler (**false positive**) |
| `k8s_unhealthy_s` | Kubernetes'in kendisinin "eksik kopya" gösterdiği süre |
| HPA: `t_metric_above_s` | HPA'nın CPU ölçümünün hedefi ilk aştığı an (metrik gecikmesi) |
| HPA: `slow_s`, `slow_hpa_idle_s` | İstemcinin `--slo-ms` (varsayılan 200 ms) üstünde yavaş olduğu süre ve bunun HPA'nın yeni pod istemediği kısmı |

Sonuçlar `report/generated/tab_views.tex` (Table V) ve `report/figures/views_gap.pdf` olarak rapora girer.

### Karşılaştırılabilecek alternatifler (en az ikisi şart)

- Rolling update: `rolling` vs `noprobe` vs `recreate` vs `fast`
- Node arızası: `tolerationSeconds` 30 vs 300
- HPA: CPU hedefi %50 vs %80
- Pod silme vs container restart vs node kaybı

## Bilerek yapılan tasarım tercihleri (raporda tartışılabilir)

- API `STARTUP_DELAY_SECONDS=5` ile **yavaş açılır**: probe olmazsa trafik henüz
  hazır olmayan pod'a gider → bu, `noprobe` varyantında hatalar olarak görünür.
- `preStop: sleep 5` — pod kapanırken endpoint listesinden çıkması için süre tanır.
- `maxUnavailable: 0` — güncelleme sırasında kapasite düşmez.
- Topology spread — replikalar iki worker'a dağılır, tek node kaybı tüm servisi düşürmez.
- Güvenlik: non-root kullanıcı, read-only root filesystem, tüm capability'ler düşürülmüş,
  seccomp RuntimeDefault, opsiyonel NetworkPolicy (frontend→api→redis).
- HPA scale-down penceresi 60 sn (varsayılan 300 sn) — deneyler kısa sürsün diye.

## Bilinen sınırlamalar (raporun "Limitations" bölümüne)

- Durum `kubectl` ile ~0.25–1 sn aralıklarla sorgulanır; ölçüm çözünürlüğü bu kadardır.
- Node testi varsayılan olarak Redis'in **olmadığı** worker'ı durdurur; Redis'li node
  durursa tüm API pod'ları readiness'i kaybeder (Redis'in toleration'ı 300 sn).
- metrics-server ~15 sn'de bir ölçer; HPA kararları bu gecikmeyi içerir.
- Yük üreteci aynı makinede çalışır; kümeyle CPU paylaşır.
- kind node'ları container'dır; gerçek bir VM/node arızasından farklıdır.
- Tek makine, tek Redis replikası (Redis kendisi tek hata noktası).

## Temizlik

```powershell
.\cluster\teardown.ps1
```

Yerel olduğu için maliyet 0'dır; rapordaki maliyet bölümü için aynı kurulumun
yönetilen bir Kubernetes servisindeki (EKS/AKS/GKE) aylık maliyetini fiyat
hesaplayıcılarıyla tahmin edip erişim tarihleriyle birlikte vermelisin.
