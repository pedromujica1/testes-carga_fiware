# Monitoramento e funções auxiliares: escalabilidade vertical FIWARE

Tudo roda **no servidor**, dentro de `~/fiware`. Os resultados de cada rodada ficam em `~/fiware/resultados/`.

---

## 1. O que rodar e quando

| Momento | O que | Onde |
|---|---|---|
| **Uma vez** | criar `helpers.sh` e copiar `analisar.py` | seção 2 |
| **Cada terminal novo** | carregar as funções: `source helpers.sh` | seção 2.3 |
| **Antes** do teste | `antes <tag>`: guarda o `.env`, o throttling e a contagem de linhas | seção 3.1 |
| **Durante** o teste | `monitora <tag>`: **só** o loop do `docker stats` (as outras funções não rodam aqui) | seção 3.2 |
| **Depois** do teste | `depois <tag>`: espera o flush do Cygnus, guarda o snapshot final e faz as checagens | seção 3.3 |
| **Depois** | `python3 analisar.py ...`: resumo no terminal e relatório em `.md` | seção 3.4 |

`helpers.sh` só **define** as funções. Elas são chamadas antes e depois do teste, e durante o teste roda apenas o `monitora`.

---

## 2. Preparação (uma vez)

### 2.1 Criar o `helpers.sh` (substitui a versão anterior)

```bash
cat > ~/fiware/helpers.sh <<'EOF'
# Funções auxiliares. Use dentro de ~/fiware (cd ~/fiware && source helpers.sh)

CONTAINERS="fiware-orion-1 fiware-iotagent-lora-1 fiware-mongodb-1 fiware-cygnus db-postgres mosquitto"

cpu_stat() {   # throttling de CPU por container (cgroup v2)
  for c in $CONTAINERS; do
    id=$(docker inspect -f '{{.Id}}' $c)
    echo "$c $(grep -E 'nr_periods|nr_throttled|throttled_usec' /sys/fs/cgroup/system.slice/docker-$id.scope/cpu.stat | tr '\n' ' ')"
  done
}

rows() {       # linhas inseridas pelo Cygnus (contador acumulado: a análise usa a diferença antes/depois)
  docker exec db-postgres psql -U postgres -d postgres -tAc "SELECT coalesce(sum(n_tup_ins),0) FROM pg_stat_user_tables WHERE schemaname='openiot'"
}

antes() {      # uso: antes <tag> [arquivo.env]   (sem o 2º argumento usa o .env)
  mkdir -p resultados
  cp "${2:-.env}" "resultados/$1.env"
  cpu_stat > "resultados/$1.antes"
  rows > "resultados/$1.rows_antes"
  echo "snapshot ANTES ok: $1"
}

monitora() {   # uso: monitora <tag>   (Ctrl+C assim que o teste terminar)
  echo "monitorando $1 (Ctrl+C ao fim do teste)..."
  while true; do
    docker stats --no-stream --format '{{.Name}},{{.CPUPerc}},{{.MemUsage}}' | sed "s/^/$(date +%T),/"
    sleep 5
  done > "resultados/$1.stats.csv"
}

checagens() {  # OOM, reinícios, erros do Cygnus e fila do Orion
  docker inspect $(docker compose ps -aq) --format '{{.Name}} OOM={{.State.OOMKilled}} restarts={{.RestartCount}} exit={{.State.ExitCode}}'
  echo "--- Cygnus (canal/exception) ---"
  docker logs --since 10m fiware-cygnus 2>&1 | grep -iE "channel|exception" | tail -20
  echo "--- Orion /statistics ---"
  curl -s localhost:1026/statistics | python3 -m json.tool | head -60
}

depois() {     # uso: depois <tag>
  echo "aguardando flush do Cygnus (batch_timeout = 30 s)..."
  sleep 40
  cpu_stat > "resultados/$1.depois"
  rows > "resultados/$1.rows_depois"
  echo "snapshot DEPOIS ok: $1"
  checagens
}
EOF
```

### 2.2 Copiar o `analisar.py`

Coloque o `analisar.py` em `~/fiware/` (ao lado da pasta `resultados/`). Só precisa do Python 3, sem instalar nada.

### 2.3 Carregar as funções (em cada terminal novo)

```bash
cd ~/fiware && source helpers.sh
```

---

## 3. Uma rodada, passo a passo

Defina a tag da rodada, com o padrão `<configuração>_rps<taxa>_r<repetição>`:

```bash
tag=moderado_rps1000_r1        # exemplos: restrito_rps500_r3 | orion0.5_rps1000_r2
```

Cada repetição precisa de uma tag própria.

### 3.1 Antes do teste

```bash
antes $tag                              # usa o .env
antes $tag perfis/moderado.env          # se a rodada usou um arquivo de perfil
```

### 3.2 Durante o teste (segundo terminal no servidor)

```bash
cd ~/fiware && source helpers.sh
monitora $tag
```

Em seguida, dispare o JMeter no cliente. Dê **Ctrl+C assim que o teste terminar**, senão o tempo ocioso dilui as médias.

### 3.3 Depois do teste

```bash
depois $tag
```

Leva cerca de 40 s por causa do flush do Cygnus e imprime as checagens de OOM, reinícios, erros de canal e a fila do Orion.

### 3.4 Resumo e relatório

```bash
python3 analisar.py $tag                                   # uma rodada, no terminal
python3 analisar.py $tag --md $tag.md                      # idem + relatório em Markdown (resultados/$tag.md)
python3 analisar.py --md relatorio.md --csv resumo.csv     # todas as rodadas + resumo geral e sugestões
```

Para analisar só um grupo de rodadas (exemplo: todas do perfil moderado):
```bash
python3 analisar.py $(ls resultados/moderado_*.stats.csv | xargs -n1 basename | sed 's/.stats.csv//') --md moderado.md
```

---

## 4. Arquivos gerados por rodada (`resultados/`)

| Arquivo | Conteúdo | Gerado por |
|---|---|---|
| `<tag>.env` | limites usados na rodada | `antes` |
| `<tag>.antes` / `<tag>.depois` | throttling de CPU por container | `antes` / `depois` |
| `<tag>.rows_antes` / `<tag>.rows_depois` | linhas inseridas no Postgres | `antes` / `depois` |
| `<tag>.stats.csv` | CPU e memória a cada 5 s (`hora,container,CPU%,MEM`) | `monitora` |
| `<tag>.md`, `relatorio.md` | relatório em Markdown | `analisar.py --md` |
| `resumo.csv` | tabela para o artigo | `analisar.py --csv` |

---

## 5. Como ler o resultado

CPU em núcleos (`docker stats` 100% = 1 núcleo).

| Coluna / diagnóstico | Significado |
|---|---|
| **thr %** | percentual de períodos em que o container foi barrado pelo limite de CPU |
| **pico/lim** | pico de CPU dividido pelo limite |
| **CPU LIMITADA** | `thr %` ≥ 5 ou pico/lim ≥ 90%: o limite de CPU é o gargalo daquele componente |
| **folga** | pico < 30% do limite |
| **MEM PERTO DO LIMITE** | pico de memória ≥ 85% do limite |
| **escritas** | (`rows_depois` − `rows_antes`) ÷ 4 |

Cuidados:
- Consumo baixo **não** prova que o componente não é o gargalo: ele pode estar esperando outro (ex.: Orion folgado porque o Cygnus está limitado). Olhe sempre o `thr %` e a cadeia inteira.
- Rodada com `OOM=true`, `restarts` > 0 ou erro de canal no Cygnus é **inválida**: refaça.
- As sugestões para o `.env` só valem na **calibração**. Depois de congelar o baseline, não redistribua recursos entre as rodadas.

---

## 6. Se algo não funcionar

| Sintoma | O que conferir |
|---|---|
| `cpu_stat` devolve linhas vazias | nomes dos containers: `docker ps --format '{{.Names}}'` (ajuste `CONTAINERS` no `helpers.sh`); caminho do cgroup: `ls /sys/fs/cgroup/system.slice \| grep docker- \| head` |
| `rows` devolve vazio ou `0` | schema/tabelas: `docker exec db-postgres psql -U postgres -d postgres -c '\dn'` e `-c '\dt openiot.*'` |
| `analisar.py` não acha arquivos | rode dentro de `~/fiware`; confira `ls resultados/*.stats.csv` |
| `.stats.csv` vazio | o `monitora` foi interrompido antes da primeira amostra (~5 s); repita a rodada |
| `docker compose ps -aq` falha | rode a partir de `~/fiware` (onde está o `docker-compose.yaml`) |
