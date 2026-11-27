# Fig. 1 — Mimari diyagramı çizim rehberi

Ders yönergesi mimari diyagramının **senin tarafından çizilmesini** istiyor (Bölüm 4.1,
şablonda III-A). Bu yüzden diyagram otomatik üretilmiyor; aşağıdaki liste yalnızca neyin
gösterilmesi gerektiğini söyler. Çizimi, yerleşimi ve etiketlerin İngilizce ifadesini sen yap.

- Araç: [draw.io / diagrams.net](https://app.diagrams.net) (masaüstü sürümü de olur).
- Çıktı: `report/figures/architecture.pdf` (vektör). Dosya oradaysa `report/main.tex`
  onu Fig. 1 olarak kendiliğinden alır; yoksa yerinde çerçeveli bir "PLACEHOLDER" kutusu çıkar.
- Kaynak dosyayı da sakla: `report/figures/architecture.drawio` (depoya koy; değerlendirici
  çizimin sana ait olduğunu görebilsin).

> Çizmeden önce gerçek durumu doğrula; manifestler değişmiş olabilir:
>
> ```powershell
> kubectl get nodes -o wide
> kubectl get deploy,svc,hpa,networkpolicy -n k8s-lab
> ```
>
> Diyagramdaki kopya sayıları, portlar ve imaj adları `k8s/*.yaml` ile **aynı** olmalı.
> Aşağıdaki değerler bu rehber yazılırken (16 Kasım 2026) manifestlerde görülenlerdir.

## 1. Çizilecek kutular (dıştan içe)

| # | Bileşen | Diyagramda nasıl | Etikette bulunması gerekenler |
|---|---------|------------------|-------------------------------|
| 1 | Kullanıcı / yük üreteci | Sol kenarda kişi ya da istemci simgesi | `Client / load generator (Python, scripts/lib.py)` |
| 2 | Ana makine | En dış çerçeve | İşletim sistemi, `Docker` (sürümler Table I'de, buraya yazmana gerek yok) |
| 3 | kind kümesi | Ana makinenin içinde çerçeve | `kind cluster "k8s-lab"` |
| 4 | Düğümler | Küme içinde üç kutu (her biri bir Docker konteyneri) | `control-plane`, `worker`, `worker2` |
| 5 | Control plane bileşenleri | control-plane kutusunun içinde küçük kutular | `kube-apiserver`, `etcd`, `scheduler`, `controller-manager` |
| 6 | Namespace | İki worker'ı kapsayan kesikli çerçeve | `namespace: k8s-lab` |
| 7 | frontend | Deployment kutusu, içinde 2 pod | `frontend (nginx), 2 replicas`, Service `NodePort 30080 -> 8080` |
| 8 | api | Deployment kutusu, içinde 3 pod | `api (Flask), 3 replicas`, Service `ClusterIP :8080`, probe'lar: startup / readiness / liveness |
| 9 | redis | Deployment kutusu, 1 pod | `redis, 1 replica`, Service `ClusterIP :6379` (tek hata noktası olduğunu belirtebilirsin) |
| 10 | HPA | api'nin yanında küçük kutu | `HorizontalPodAutoscaler: min 2, max 10, CPU target` (deneyde kullandığın hedefler) |
| 11 | metrics-server | `kube-system` içinde küçük kutu | `metrics-server` |
| 12 | observer | Deployment kutusu, 1 pod, **control-plane düğümünün içinde** | `observer (Python), 1 replica`, `ServiceAccount + RBAC (least privilege)`; worker durdurulunca pano ayakta kalsın diye control-plane'e sabit |

Pod'ları worker düğümlerinin **içine** yerleştir (hangi pod hangi düğümde: `kubectl get pods -n k8s-lab -o wide`).
api pod'larının iki worker'a dağıldığı görülmeli; düğüm arızası deneyi bunun üzerine kurulu.

## 2. Oklar (yön zorunlu)

İstek yolu — düz, kalın oklar, üzerinde protokol ve port:

1. `Client` → `localhost:30080` (kind port eşlemesi) → `frontend` Service — `HTTP :30080`
2. `frontend` pod'ları → `api` Service → `api` pod'ları — `HTTP :8080` (Service'in pod'lar arasında yük dağıttığını göster)
3. `api` pod'ları → `redis` Service → `redis` pod'u — `TCP :6379`

Kontrol yolu — kesikli, ince oklar (istek yolundan ayırt edilsin):

4. `metrics-server` → `HPA` — `CPU metrics`
5. `HPA` → `api` Deployment — `scale replicas`
6. `kubelet` → `api` pod'ları — `probes (/healthz, /readyz)`
7. `Deployment/ReplicaSet controller` → `api` pod'ları — `recreate / rolling update`
8. `frontend` → `observer` — `HTTP /cluster/*` (pano), `observer` → `kube-apiserver` — `REST (SA token)`

Ölçüm yolu — araştırma sorusunun iki görünümü (farklı renk, ör. turuncu):

9. `Client / load generator` → `frontend` — **Client view** (her isteğin sonucu)
10. Ölçüm scripti → `kube-apiserver` — **Kubernetes view** (`kubectl get deploy api`, 0.5 sn'de bir `readyReplicas`)

Lejant ekle: düz ok = istek yolu, kesikli ok = kontrol yolu.

## 3. Deneyleri diyagramda işaretle (isteğe bağlı ama faydalı)

Üç deneyin sisteme nerede dokunduğunu küçük numaralı işaretlerle gösterebilirsin:

- (1) Self-healing: silinen pod, çöken konteyner, durdurulan `worker2` düğümü
- (2) Rolling update: `api` Deployment'ı (`api:1.0` → `api:2.0`)
- (3) Horizontal scaling: HPA + `api` kopyaları

## 4. Biçim kuralları

- Şablon kuralı: **her bileşen etiketli olacak ve isteklerin yönü görünecek.**
- Tüm etiketler İngilizce (rapor İngilizce).
- Tek sütuna sığmalı: genişlik yaklaşık 8,8 cm. Yazılar küçültüldüğünde okunmalı;
  draw.io'da en az 10–11 pt kullan ve sayfayı 1:1 ölçekte dışa aktar. Sığmıyorsa
  `main.tex` içinde `figure*` ile iki sütuna yayabilirsin ama bu sayfa sınırını zorlar.
- Siyah-beyaz baskıda da anlaşılır olsun: bilgiyi yalnızca renkle verme.
- Simge kullanacaksan resmi Kubernetes simge setini kullan (draw.io: *More Shapes → Kubernetes*).
  Bulut sağlayıcı simgesi kullanma; bu proje yerel.
- Gizli bilgi (parola, token, kullanıcı adı içeren yol) koyma.

## 5. Dışa aktarma

1. draw.io: **File → Export as → PDF…**
2. **Crop** işaretli, **Transparent Background** işaretsiz, **Include a copy of my diagram** isteğe bağlı.
3. `report/figures/architecture.pdf` olarak kaydet.
4. `.\report\build.ps1` çalıştır ve PDF'te Fig. 1'i kontrol et.
5. `report/main.tex` içinde Fig. 1 alt yazısını (`\caption`) kendi cümlenle yaz ve metinde
   `Fig.~\ref{fig:architecture}` ile an.

## 6. Kontrol listesi

- [ ] Kullanıcı, ağ yolu, işlem (pod'lar) ve depolama/durum (Redis) görünüyor
- [ ] 1 control-plane + 2 worker ayrı ayrı görünüyor
- [ ] Kopya sayıları ve portlar manifestlerle aynı
- [ ] İstek okları yönlü ve port etiketli; kontrol okları kesikli
- [ ] Lejant var
- [ ] Çizim bana ait; `.drawio` kaynağı depoda
- [ ] `report/figures/architecture.pdf` vektör ve tek sütunda okunuyor
