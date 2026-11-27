# Kubernetes kavramları — bu projede neyin ne olduğu

Bu dosya senin anlaman için. Rapor metni değil; raporu kendi cümlelerinle yazman gerekiyor.
Her kavramın yanında **projede nerede** olduğu ve **panoda nerede** gördüğün yazıyor.
Pano: http://127.0.0.1:30080

## 1. Büyük resim

```
Senin bilgisayarın (Windows)
└─ Docker Desktop
   ├─ container: k8s-lab-control-plane   ← bir "node" (Kubernetes'in beyni)
   ├─ container: k8s-lab-worker          ← bir "node" (uygulamalar burada çalışır)
   └─ container: k8s-lab-worker2         ← bir "node"
        └─ içinde pod'lar → pod'ların içinde senin container'ların
```

Gerçek bulutta her node ayrı bir sanal makinedir. **kind** ("Kubernetes in Docker") bunu
taklit eder: her node'u bir Docker container'ı olarak çalıştırır. Docker Desktop'ta
gördüğün 3 container bu yüzden var; uygulama container'ların onların *içinde* çalışıyor,
o yüzden Docker Desktop'ta tek tek görünmüyorlar. Onları görmek için pano var.

## 2. Kavramlar

| Kavram | Ne demek | Projede | Panoda |
|---|---|---|---|
| **Cluster (küme)** | Birlikte yönetilen node'ların tamamı | `cluster/kind-config.yaml` | Tüm "Cluster" bölümü |
| **Node** | Kümedeki bir makine | 1 control-plane + 2 worker | Yeşil/kırmızı çerçeveli büyük kutular |
| **Control plane** | Kubernetes'in kendisi: API server (her şeyin konuştuğu kapı), scheduler (pod'u hangi node'a koyacağına karar verir), controller'lar (istenen durumu sağlar), etcd (veritabanı) | `k8s-lab-control-plane` | Soldaki kutu |
| **kubelet** | Her node'daki ajan: container'ları başlatır, probe'ları çalıştırır, ölen container'ı yeniden başlatır | her node'da | "restarted by the kubelet" satırları |
| **Pod** | Kubernetes'in çalıştırdığı en küçük birim: bir (veya birkaç) container + kendi IP adresi. **Tamir edilmez, yenisi yaratılır.** | api ×3, frontend ×2, redis ×1, observer ×1 | Node kutularının içindeki kartlar |
| **Deployment** | "Bu imajdan N kopya çalışsın" beyanı | `k8s/20-api.yaml` → `replicas: 3` | "Workloads" tablosu |
| **ReplicaSet** | Deployment'ın emrindeki sayaç: pod sayısı N'den azsa yenisini yaratır | otomatik oluşur | "created by its ReplicaSet" satırları |
| **Service** | Değişen pod'ların önünde sabit bir isim/IP; istekleri **Ready** pod'lara dağıtır | `api`, `redis`, `observer` (ClusterIP), `frontend` (NodePort 30080) | "Client traffic" – her kare bir istek, renk = cevap veren pod |
| **Namespace** | Küme içinde isim alanı/klasör | `k8s-lab` | başlıkta |
| **Image (imaj)** | Container'ın paketlenmiş hali | `cloudproj/api:1.0` ve `:2.0` | pod kartındaki `v1.0` / `v2.0` rozeti |

## 3. Self-healing nasıl çalışıyor (deney 1)

Kubernetes'in temel fikri **istenen durum ↔ gerçek durum** döngüsüdür. Sen "3 api pod'u
olsun" dersin; controller'lar sürekli sayar, eksikse tamamlar.

| Arıza | Kim fark eder | Ne olur | Bizde ölçülen (tek deneme) |
|---|---|---|---|
| **Pod silinir** (`kill`) | ReplicaSet controller, anında | Yeni pod yaratılır, ~5 sn açılış + probe | ~8 sn, 0 hata |
| **Container takılır** (`break` → `/healthz` 500 döner) | kubelet, liveness probe ile: 5 sn arayla 3 başarısızlık | Container yeniden başlatılır (pod aynı, restart sayısı artar) | ~24 sn |
| **Node ölür** (`docker stop k8s-lab-worker2`) | Control plane, node ~40 sn haber vermeyince NotReady yapar | `tolerationSeconds` (bizde 30) dolunca pod'lar başka node'da yeniden yaratılır | ~80 sn |

Neden pod silmede hata yok? Çünkü 3 kopya var ve Service sadece Ready olanlara gönderiyor.
Neden node kaybında hata var? Çünkü Kubernetes node'un öldüğünü ~40 sn anlamıyor; o sürede
Service ölü pod'lara da istek göndermeye devam ediyor.

İlgili ayarlar (`k8s/20-api.yaml`): `livenessProbe` (periodSeconds 5, failureThreshold 3),
`tolerations` (30 sn), `topologySpreadConstraints` (kopyaları node'lara yay).

## 4. Probe'lar (sağlık kontrolleri)

| Probe | Sorduğu soru | Başarısız olursa | Bizde |
|---|---|---|---|
| **startupProbe** | Uygulama açıldı mı? | Bekler (30 denemeye kadar), sonra restart | `/healthz`, 1 sn arayla |
| **readinessProbe** | Şu an trafik alabilir mi? | Service'ten çıkarılır (öldürülmez) | `/readyz` → Redis'e ulaşabiliyor mu |
| **livenessProbe** | Takılıp kaldı mı? | Container yeniden başlatılır | `/healthz` |

API bilerek 5 sn geç açılıyor (`STARTUP_DELAY_SECONDS=5`), gerçek uygulamaların yavaş
açılmasını taklit etmek için. Probe yoksa Kubernetes container başlar başlamaz "hazır"
sayar ve istek gönderir → hata. `noprobe` varyantı bunu ölçüyor.

## 5. Rolling update (deney 2)

Yeni versiyona kesintisiz geçiş. `k8s/20-api.yaml` → `strategy`:

- `maxSurge: 1` → geçiş sırasında en fazla 1 fazladan pod (3+1=4)
- `maxUnavailable: 0` → hazır pod sayısı hiç 3'ün altına düşmesin

Sıra: yeni v2 pod yarat → Ready olmasını bekle → bir eski v1 pod'u kapat → tekrarla.
Panoda "Rolling update" düğmesine basınca rozetlerin tek tek v2.0'a döndüğünü görürsün.

`preStop: sleep 5`: pod kapanmadan önce 5 sn bekler ki Service onu listeden çıkarmaya
vakit bulsun (yoksa tam o anda gelen istek hata alır).

| Varyant | Ne değişiyor | Beklenen |
|---|---|---|
| `rolling` | temel ayar | yavaş ama hatasız |
| `fast` | `maxSurge: 100%` – tüm yeni pod'lar aynı anda | hızlı, hatasız, geçici olarak 2 kat kaynak |
| `noprobe` | probe ve preStop yok | Kubernetes "bitti" der ama uygulama hazır değil → hata |
| `recreate` | önce hepsini kapat, sonra yenilerini aç | kesinti var, ama iki versiyon asla aynı anda çalışmaz |

## 6. Yatay ölçekleme – HPA (deney 3)

Horizontal Pod Autoscaler ~15 sn'de bir şunu hesaplar:

```
istenen kopya = tavan( şimdiki kopya × şimdiki CPU% ÷ hedef CPU% )
```

CPU% = kullanılan CPU ÷ pod'un **request**'i (bizde `requests.cpu: 100m` = 0.1 çekirdek).
Örnek: 3 pod, ortalama %61, hedef %50 → tavan(3 × 61 ÷ 50) = 4 pod.

Ölçümü **metrics-server** yapar (o da ~15 sn'de bir). Yani yük geldikten sonra ilk karar
en az 15–30 sn gecikir — "elastiklik anlık değildir" bulgusunun kaynağı bu.
Hedef %80 olunca daha geç ve daha az büyür (daha ucuz ama daha yavaş cevap).
Küçülme bilerek yavaştır (`stabilizationWindowSeconds`, bizde 60, varsayılan 300):
yük dalgalanırken sürekli aç-kapa yapmasın diye.

## 7. Güvenlik ve paylaşılan sorumluluk (rapor bölümü için ipuçları)

Projede yaptıkların (hepsi *müşterinin* sorumluluğundaki katman):
- Container root değil (`runAsNonRoot`), dosya sistemi salt-okunur, tüm Linux yetkileri düşürülmüş
- **RBAC en az yetki**: observer sadece `k8s-lab` içinde pod silebilir / deployment yamalayabilir
  (`k8s/25-observer.yaml`). Dürüst sınırlama: pano düğmelerinde kimlik doğrulama yok.
- NetworkPolicy (opsiyonel): sadece frontend→api→redis
- Kaynak limitleri: bir pod tüm node'u tüketemez

Yönetilen serviste (EKS/AKS/GKE) sağlayıcı control plane'i, etcd'yi, fiziksel güvenliği
üstlenir; worker node yamaları, RBAC, network policy, imaj güvenliği, uygulama ve veri
sende kalır. Yerelde (kind) **her şey** sende.

## 8. Sunumda sorulabilecekler (cevabı kendi cümlenle hazırla)

1. Pod ile container arasındaki fark ne? Pod ile node?
2. Pod'u sildiğinde yenisini kim, neden yaratıyor?
3. Liveness ile readiness farkı? Hangisi restart ettirir?
4. Container restart neden pod silmeden daha uzun sürdü? (ipucu: 5 sn × 3 deneme)
5. Node kaybında neden ~80 sn? Hangi iki bekleme süresi toplanıyor?
6. `maxSurge` / `maxUnavailable` ne işe yarar? `fast` neden daha hızlı, bedeli ne?
7. `noprobe`'da Kubernetes 2 sn'de "bitti" dedi ama hatalar neden sürdü?
8. HPA %50 hedefte neden 6, %80'de neden 3 pod'a çıktı? Formülle göster.
9. Redis neden tek hata noktası? Nasıl düzeltilirdi?
10. Bu ölçümler gerçek bulutta neden farklı çıkabilir? (kind node'u = container, tek makine…)
11. Yerelde maliyet 0; EKS/AKS/GKE'de neye para ödenir?

Kendin denemek için: panoyu aç, bir api pod'unun üstüne gel, **kill**'e bas ve
"What just happened" panelini izle. Sonra **break**'i dene ve farkı gör.
