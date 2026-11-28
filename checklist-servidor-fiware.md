# Checklist do pcServidor: escalabilidade vertical FIWARE

Servidor: `ccsc-lscdesktop6` (Ryzen 7 5700G, 31 GiB, Ubuntu 24.04). Cliente (JMeter): outra máquina, ligada por cabo direto numa sub-rede própria (IPs fixos, ver **C**).
Faça **A** e **B** com internet. Se o servidor tiver uma única porta de rede, o cabo (**C**) vem por último.

---

## A. Preparar o servidor (uma vez)

- [ ] **Parar o ShareLaTeX** (não será mais usado; não apague os volumes ainda)
```bash
docker stop nginx sharelatex mongo redis
docker update --restart=no nginx sharelatex mongo redis
docker ps    # não deve sobrar nada rodando
```

- [ ] **Instalar ferramentas**
```bash
sudo apt update && sudo apt install -y iperf3 openssh-server ethtool netcat-openbsd curl
```

- [ ] **Evitar suspensão e atualizações automáticas durante os testes**
```bash
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
sudo systemctl stop unattended-upgrades
```

- [ ] **Desligar SMT e fixar o governor** (voltam ao normal ao reiniciar; refaça após reboot)
```bash
echo off | sudo tee /sys/devices/system/cpu/smt/control
echo performance | sudo tee /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor
nproc                                                          # deve mostrar 8
cat /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor | sort | uniq -c
```

- [ ] **Copiar o projeto** do PC antigo e **substituir** `docker-compose.yaml` e `.env` pelos novos
```bash
mkdir -p ~/fiware && scp -r fiware-user@IP_DO_PC_ANTIGO:~/Desktop/fiware/fiware-project/docker/. ~/fiware/
# copie para ~/fiware os docker-compose.yaml e .env novos (sobrescrevendo) e o analisar.py
cd ~/fiware
ls -a                    # config cygnus data log postgres prometheus docker-compose.yaml .env
grep -E "listener|allow_anonymous" config/mosquitto.conf    # precisa ter: listener 1883 e allow_anonymous true
chmod -R a+rwX data log
```

---

## B. Subir a pilha e provisionar

- [ ] **Conferir portas livres e subir**
```bash
cd ~/fiware
ss -tlnp | grep -E ':(27017|1026|4041|5432|5055|5080|1883|9002|8080|9090)\b'    # deve ficar vazio
docker compose pull
docker compose up -d
docker compose ps
```

- [ ] **Provisionar** (a pilha nova começa vazia): rode os mesmos scripts/`curl` do artigo para criar o service group e os dispositivos no IoT Agent e a subscription Orion → Cygnus. Conferir:
```bash
curl -s localhost:1026/v2/subscriptions | head -c 400
curl -s localhost:4041/iot/devices -H 'fiware-service: openiot' -H 'fiware-servicepath: /' | head -c 400   # ajuste service/servicepath se forem outros
```

- [ ] **Registrar o ambiente** (para replicar)
```bash
mkdir -p ~/fiware/resultados
{ uname -r; lscpu | grep -E "Model name|^CPU\(s\)|Thread|MHz"; free -h; docker --version; docker compose version; } > resultados/ambiente.txt
docker compose images > resultados/versoes.txt
```

- [ ] **Monitoramento:** criar o `helpers.sh` e copiar o `analisar.py` (ver `monitoramento-fiware.md`, seção 2).

---

## C. Rede isolada: IP fixo em cada PC (cabo direto)

Ideia: o cabo liga os dois PCs direto, e cada um recebe um **IP fixo numa sub-rede só deles**, sem gateway nem DNS. Assim o tráfego do teste passa só pelo cabo, sem concorrer com a rede do lab. Se o servidor tiver uma única porta de rede, faça este bloco por último.

| PC | IP | Máscara |
|---|---|---|
| pcServidor | `10.99.99.1` | `/24` (255.255.255.0) |
| pcCliente (JMeter) | `10.99.99.2` | `/24` (255.255.255.0) |

- [ ] **Confirmar que a faixa está livre** (em cada PC; a saída deve ficar vazia)
```bash
ip -4 route | grep 10.99.99
```

- [ ] **Ligar o cabo e achar a interface** (em cada PC)
```bash
ip -br link                                              # achar a interface (ex.: enp3s0)
sudo ethtool enp3s0 | grep -E "Speed|Link detected"      # esperado: 1000Mb/s e yes
```

- [ ] **No servidor** (IP `10.99.99.1`, sem gateway)
```bash
sudo nmcli connection add type ethernet ifname enp3s0 con-name teste-direto \
  ipv4.method manual ipv4.addresses 10.99.99.1/24 ipv4.never-default yes ipv6.method disabled
sudo nmcli connection up teste-direto
```

- [ ] **No cliente** (IP `10.99.99.2`, sem gateway)

Ubuntu (troque `enp3s0` pela interface do cliente):
```bash
sudo nmcli connection add type ethernet ifname enp3s0 con-name teste-direto \
  ipv4.method manual ipv4.addresses 10.99.99.2/24 ipv4.never-default yes ipv6.method disabled
sudo nmcli connection up teste-direto
```
Windows (PowerShell como administrador; deixe gateway e DNS em branco):
```powershell
New-NetIPAddress -InterfaceAlias "Ethernet" -IPAddress 10.99.99.2 -PrefixLength 24
```

- [ ] **Testar nos dois sentidos**
```bash
# no servidor
ping -c 4 10.99.99.2
iperf3 -s                                # no cliente: iperf3 -c 10.99.99.1  (esperado ~940 Mbits/s; anote o resultado)

# no cliente
ping -c 4 10.99.99.1
ip route get 10.99.99.1                  # deve mostrar a interface do cabo
nc -zv 10.99.99.1 1883                   # Mosquitto
curl http://10.99.99.1:1026/version      # Orion
ssh pedro@10.99.99.1                     # opcional: controlar o servidor pelo cabo
```
Se o cliente for Windows, o firewall dele bloqueia ping por padrão: faça o ping a partir do cliente e teste as portas.

- [ ] **JMeter no cliente** aponta para `10.99.99.1` (Mosquitto `1883`, Orion `1026`).

Desfazer (em cada PC): `sudo nmcli connection delete teste-direto`

---

## D. Estratégia e rodadas

### D.1 Estratégia: três etapas

| Etapa | O que fazer | Pergunta que responde |
|---|---|---|
| **1. Calibração** | pico (1000 RPS) com limites folgados; use o resumo do `analisar.py` e ajuste o `.env` até nenhum container ficar limitado no baseline | qual é a demanda natural de cada componente? |
| **2. Perfis globais** | três perfis aplicados a **todos** os componentes de uma vez: **agressivo** (tetos folgados, ninguém limitado: referência), **moderado** (~1,0 a 1,5× o pico observado) e **restrito** (~0,5× o pico) | escalar a pilha inteira melhora o desempenho? onde satura? |
| **3. Varredura por componente** | só nos componentes que as etapas 1 e 2 mostrarem limitados (`thr %` alto): um por vez em `0.25 / 0.5 / 1 / 2 / 4` CPUs, o resto no baseline | qual componente é o gargalo? |

Por que não só dois perfis (agressivo e moderado): dois pontos não mostram se o ganho é linear ou se satura, e como tudo muda junto você não sabe qual componente causou a diferença. Com três perfis já aparece a curva, e a etapa 3 atribui o efeito a um componente.

Estimativa com 3 taxas (baixa, média e pico) e 5 repetições: perfis globais = 3 × 3 × 5 = **45 rodadas**; varredura em 2 componentes × 4 níveis × 3 taxas × 5 = **120 rodadas**. Cada rodada leva cerca de 1 min de teste, mais a recriação dos containers e o `depois` (~40 s).

Regras para manter a comparação válida:
- **Congele** o baseline (`cp .env resultados/baseline.env`) e não redistribua recursos entre as rodadas das etapas 2 e 3.
- Nos perfis globais, varie a **CPU**. Mantenha a memória do baseline, exceto onde a calibração mostrar pressão. O IoT Agent precisa de pelo menos 5g por causa do heap de 4096 MB do Node.
- Cada arquivo de perfil é uma cópia **completa** do `.env`, incluindo `COMPOSE_PROJECT_NAME=fiware`.

### D.2 Criar os perfis (uma vez, depois da calibração)

```bash
cd ~/fiware && mkdir -p perfis
cp .env perfis/agressivo.env     # baseline folgado já calibrado
cp .env perfis/moderado.env      # edite os *_CPUS para ~1,0 a 1,5x o pico observado
cp .env perfis/restrito.env      # edite os *_CPUS para ~0,5x o pico observado
```

### D.3 Para cada rodada

- [ ] **1. Aplicar a configuração e recriar**
```bash
cd ~/fiware
# perfil completo:
docker compose --env-file perfis/moderado.env up -d --force-recreate
# ou um nível único no .env padrão (exemplo: Orion com 0.5 CPU):
sed -i 's/^ORION_CPUS=.*/ORION_CPUS=0.5/' .env && docker compose up -d --force-recreate

# conferir o que foi aplicado (0.5 CPU = 500000000):
docker inspect $(docker compose ps -q) --format '{{.Name}} cpus={{.HostConfig.NanoCpus}} mem={{.HostConfig.Memory}}'
```
Limpe os dados da rodada anterior como você fazia no artigo e reprovisione se necessário.

- [ ] **2. Monitorar e medir:** `antes` → `monitora` (durante o JMeter) → `depois` → `analisar.py`. Os comandos estão no `monitoramento-fiware.md` (seção 3).

- [ ] **3. Repetir** 5× por configuração e taxa, cada repetição com uma tag própria (`moderado_rps1000_r1`, `_r2` ...).

---

## E. Ao terminar

```bash
docker compose down            # mantém os volumes; use -v para apagar os dados
sudo nmcli connection delete teste-direto
```
Guarde a pasta `~/fiware/resultados` (contém `ambiente.txt`, `versoes.txt`, `.env` e as medições de cada rodada).
