#!/usr/bin/env python3
"""Resumo de consumo por container a partir de ~/fiware/resultados.

Uso (na pasta ~/fiware, ao lado de resultados/):
    python3 analisar.py                      # analisa todas as rodadas
    python3 analisar.py orion0.5_rps1000     # analisa uma rodada (tag)
    python3 analisar.py --csv resumo.csv     # também grava um CSV (para tabelas do artigo)
    python3 analisar.py --md relatorio.md    # também grava um relatório em Markdown
    (--csv e --md gravam em resultados/ quando o caminho não é absoluto; podem ser combinados)

Arquivos lidos por rodada (gerados pelo checklist):
    <tag>.stats.csv   docker stats a cada 5 s   (hora,container,CPU%,MEM uso / limite)
    <tag>.antes/.depois   cpu_stat (nr_periods, nr_throttled, throttled_usec)
    <tag>.rows_antes/.rows_depois   linhas inseridas no Postgres
    <tag>.env         cópia do .env da rodada (para saber o limite de CPU); se não existir = rodada SEM limites
"""
import csv
import datetime
import glob
import os
import re
import sys

DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "resultados")

# serviço (trecho do nome do container) -> (variável de CPU no .env, valor padrão)
# Casa por trecho do nome, então funciona com qualquer prefixo de projeto (docker-orion-1, fiware-orion-1, ...)
CONTAINERS = {
    "orion": ("ORION_CPUS", 2),
    "iotagent": ("IOTA_CPUS", 1),
    "mongodb": ("MONGO_CPUS", 2),
    "cygnus": ("CYGNUS_CPUS", 2),
    "postgres": ("PG_CPUS", 2),
    "mosquitto": ("MQTT_CPUS", 1),
    "cadvisor": (None, 1),      # monitor: limite fixo no compose
    "prometheus": (None, 1),    # monitor: limite fixo no compose
}


def info(nome):
    for trecho, v in CONTAINERS.items():
        if trecho in nome:
            return v
    return (None, None)


MONITORES = {"cadvisor", "prometheus"}

# Critérios do diagnóstico (ajuste se quiser)
UTIL_ALTA = 0.90      # pico de CPU >= 90% do limite
UTIL_BAIXA = 0.30     # pico de CPU < 30% do limite
THR_ALTO = 5.0        # >= 5% dos períodos com throttling
MEM_ALTA = 0.85       # pico de memória >= 85% do limite

UNIT = {"B": 1, "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9,
        "KiB": 2**10, "MiB": 2**20, "GiB": 2**30, "TiB": 2**40}


def to_bytes(txt):
    m = re.match(r"\s*([\d.]+)\s*([A-Za-z]+)", txt)
    return float(m.group(1)) * UNIT[m.group(2)]


def fmt_mem(b):
    return f"{b / 2**30:.2f}G" if b >= 2**30 else f"{b / 2**20:.0f}M"


def read_env(tag):
    env = {}
    path = f"{DIR}/{tag}.env"
    if os.path.exists(path):
        for line in open(path):
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.strip().split("=", 1)
                env[k] = v
    return env


def read_cpu_stat(path):
    out = {}
    if os.path.exists(path):
        for line in open(path):
            t = line.split()
            if len(t) >= 3:
                try:
                    out[t[0]] = dict(zip(t[1::2], map(int, t[2::2])))
                except ValueError:
                    pass
    return out


def read_int(path):
    try:
        return int(float(open(path).read().strip().split()[0]))
    except Exception:
        return None


def read_stats(tag):
    samples = {}
    for line in open(f"{DIR}/{tag}.stats.csv"):
        parts = line.rstrip("\n").split(",", 3)
        if len(parts) < 4:
            continue
        _, name, cpu, mem = parts
        try:
            cores = float(cpu.strip().rstrip("%")) / 100      # docker stats: 100% = 1 núcleo
            usage, limit = (to_bytes(x) for x in mem.split("/"))
        except Exception:
            continue
        samples.setdefault(name, []).append((cores, usage, limit))
    return samples


def analisa(tag):
    env = read_env(tag)
    sem_env = not env      # sem <tag>.env = rodada sem limites (compose original)
    samples = read_stats(tag)
    antes = read_cpu_stat(f"{DIR}/{tag}.antes")
    depois = read_cpu_stat(f"{DIR}/{tag}.depois")
    r0, r1 = read_int(f"{DIR}/{tag}.rows_antes"), read_int(f"{DIR}/{tag}.rows_depois")
    escritas = (r1 - r0) // 4 if r0 is not None and r1 is not None else None

    linhas = []
    for name, s in samples.items():
        var, padrao = info(name)
        cpu_lim = float(env.get(var, padrao)) if (padrao is not None and not sem_env) else None
        cpus = sorted(x[0] for x in s)
        cpu_avg = sum(cpus) / len(cpus)
        cpu_p95 = cpus[int(0.95 * (len(cpus) - 1))]
        cpu_max = cpus[-1]
        mem_max = max(x[1] for x in s)
        mem_lim = s[-1][2]
        util = cpu_max / cpu_lim if cpu_lim else None
        mem_util = mem_max / mem_lim if mem_lim else None

        thr_pct = thr_s = None
        a, d = antes.get(name), depois.get(name)
        if a and d and "nr_periods" in a and "nr_periods" in d:
            dp = d["nr_periods"] - a["nr_periods"]
            dt = d.get("nr_throttled", 0) - a.get("nr_throttled", 0)
            thr_pct = 100 * dt / dp if dp > 0 else 0.0
            thr_s = (d.get("throttled_usec", 0) - a.get("throttled_usec", 0)) / 1e6

        flags = []
        if (thr_pct is not None and thr_pct >= THR_ALTO) or (util is not None and util >= UTIL_ALTA):
            flags.append("CPU LIMITADA")
        if mem_util is not None and mem_util >= MEM_ALTA:
            flags.append("MEM PERTO DO LIMITE")
        if not flags and util is not None and util < UTIL_BAIXA and (mem_util or 0) < 0.5:
            flags.append("folga")
        linhas.append(dict(tag=tag, container=name, cpu_lim=cpu_lim, cpu_avg=cpu_avg,
                           cpu_p95=cpu_p95, cpu_max=cpu_max, util=util, thr_pct=thr_pct,
                           thr_s=thr_s, mem_max=mem_max, mem_lim=mem_lim, mem_util=mem_util,
                           diagnostico=", ".join(flags) or "ok", escritas=escritas, sem_limite=sem_env))
    linhas.sort(key=lambda x: x["cpu_max"], reverse=True)
    return linhas


def pct(v, casas=0):
    return "-" if v is None else f"{v * 100:.{casas}f}%"


def imprime_rodada(tag, linhas):
    esc = linhas[0]["escritas"] if linhas else None
    sem = " [sem limites]" if linhas and linhas[0]["sem_limite"] else ""
    print(f"\n=== {tag}{sem}" + (f"   (escritas: {esc})" if esc is not None else "") + " ===")
    print(f"{'container':<24}{'CPU med':>8}{'p95':>7}{'pico':>7}{'limite':>8}{'pico/lim':>10}"
          f"{'thr %':>8}{'thr s':>8}{'MEM pico':>10}{'lim':>8}{'MEM %':>7}  diagnóstico")
    for x in linhas:
        lim = "-" if x["cpu_lim"] is None else f"{x['cpu_lim']:g}"
        thr = "-" if x["thr_pct"] is None else f"{x['thr_pct']:.1f}"
        thrs = "-" if x["thr_s"] is None else f"{x['thr_s']:.1f}"
        mon = " (monitor)" if x["container"] in MONITORES else ""
        print(f"{x['container']:<24}{x['cpu_avg']:>8.2f}{x['cpu_p95']:>7.2f}{x['cpu_max']:>7.2f}"
              f"{lim:>8}{pct(x['util']):>10}{thr:>8}{thrs:>8}{fmt_mem(x['mem_max']):>10}"
              f"{fmt_mem(x['mem_lim']):>8}{pct(x['mem_util']):>7}  {x['diagnostico']}{mon}")


def agrega(todas):
    por = {}
    for x in todas:
        g = por.setdefault(x["container"], dict(cpu_max=0, util=0, thr=-1, thr_s=0, thr_tag="-",
                                                mem_max=0, mem_util=0, n=0, flags=set(), lims=set()))
        g["cpu_max"] = max(g["cpu_max"], x["cpu_max"])
        g["util"] = max(g["util"], x["util"] or 0)
        if (x["thr_pct"] or 0) > g["thr"]:
            g["thr"], g["thr_s"], g["thr_tag"] = x["thr_pct"] or 0, x["thr_s"] or 0, x["tag"]
        g["mem_max"] = max(g["mem_max"], x["mem_max"])
        g["mem_util"] = max(g["mem_util"], x["mem_util"] or 0)
        g["n"] += 1
        g["lims"].add(x["cpu_lim"])
        g["flags"].update(f for f in x["diagnostico"].split(", ") if f != "ok")
    for g in por.values():
        g["thr"] = max(g["thr"], 0)
    return dict(sorted(por.items(), key=lambda kv: kv[1]["cpu_max"], reverse=True))


def ranking_throttling(por):
    """Containers (sem os monitores) ordenados pelo pior throttling observado."""
    itens = [(n, g) for n, g in por.items() if n not in MONITORES]
    return sorted(itens, key=lambda kv: (kv[1]["thr"], kv[1]["util"]), reverse=True)


def sugestoes(por):
    out = []
    for nome, g in por.items():
        if nome in MONITORES:
            continue
        var = info(nome)[0]
        cpu_var = var or "?_CPUS"
        mem_var = cpu_var.replace("_CPUS", "_MEM")
        if len(g["lims"]) > 1:
            out.append(f"{nome}: {cpu_var} variou entre as rodadas (nível sob teste); sem sugestão de CPU")
        elif "CPU LIMITADA" in g["flags"]:
            out.append(f"{nome}: CPU no limite em alguma rodada -> subir {cpu_var} (demanda observada ~{g['cpu_max']:.2f} núcleos)")
        elif "folga" in g["flags"] and len(g["flags"]) == 1:
            out.append(f"{nome}: sobra -> {cpu_var} pode cair (pico {g['cpu_max']:.2f} núcleos)")
        if "MEM PERTO DO LIMITE" in g["flags"]:
            out.append(f"{nome}: memória perto do limite -> subir {mem_var} (pico {fmt_mem(g['mem_max'])})")
    return out


def resumo_geral(todas):
    por = agrega(todas)
    print("\n=== RESUMO GERAL (pior caso entre as rodadas analisadas) ===")
    print(f"{'container':<24}{'CPU pico':>9}{'pico/lim':>10}{'thr % max':>10}{'MEM pico':>10}{'MEM %':>7}{'rodadas':>8}")
    for nome, g in por.items():
        print(f"{nome:<24}{g['cpu_max']:>9.2f}{pct(g['util']):>10}{g['thr']:>10.1f}"
              f"{fmt_mem(g['mem_max']):>10}{pct(g['mem_util']):>7}{g['n']:>8}")
    print("\n=== RANKING DE THROTTLING (quem mais foi barrado pelo limite de CPU) ===")
    print(f"{'container':<24}{'thr % max':>10}{'thr s':>8}{'pico/lim':>10}  pior rodada")
    for nome, g in ranking_throttling(por):
        print(f"{nome:<24}{g['thr']:>10.1f}{g['thr_s']:>8.1f}{pct(g['util']):>10}  {g['thr_tag']}")
    print("\nSugestões para o .env (só vale na fase de calibração; congele o .env antes da varredura):")
    for t in sugestoes(por):
        print("  - " + t)


def escreve_md(caminho, tags, por_tag, todas):
    L = [f"# Relatório de consumo por container",
         f"",
         f"Gerado em {datetime.datetime.now():%d/%m/%Y %H:%M} por `analisar.py` ({len(tags)} rodada(s)). "
         f"CPU em núcleos (`docker stats` 100% = 1 núcleo); `thr %` = períodos barrados pelo limite de CPU.",
         ""]
    if len(tags) > 1:
        por = agrega(todas)
        L += ["## Resumo geral (pior caso entre as rodadas)", "",
              "| Container | CPU pico | pico/lim | thr % máx | MEM pico | MEM % | Rodadas |",
              "|---|---:|---:|---:|---:|---:|---:|"]
        for nome, g in por.items():
            L.append(f"| {nome} | {g['cpu_max']:.2f} | {pct(g['util'])} | {g['thr']:.1f} | "
                     f"{fmt_mem(g['mem_max'])} | {pct(g['mem_util'])} | {g['n']} |")
        L += ["", "## Ranking de throttling", "",
              "| Container | thr % máx | thr s | pico/lim | Pior rodada |", "|---|---:|---:|---:|---|"]
        for nome, g in ranking_throttling(por):
            L.append(f"| {nome} | {g['thr']:.1f} | {g['thr_s']:.1f} | {pct(g['util'])} | {g['thr_tag']} |")
        L += ["", "**Sugestões para o `.env`** (só vale na fase de calibração; congele o `.env` antes da varredura):", ""]
        L += [f"- {t}" for t in sugestoes(por)] or ["- nenhuma"]
        L.append("")
    L += ["## Rodadas", ""]
    for tag in tags:
        linhas = por_tag[tag]
        esc = linhas[0]["escritas"] if linhas else None
        sem = " [sem limites]" if linhas and linhas[0]["sem_limite"] else ""
        L += [f"### {tag}{sem}" + (f" (escritas: {esc})" if esc is not None else ""), "",
              "| Container | CPU méd | p95 | pico | Limite | pico/lim | thr % | thr s | MEM pico | MEM lim | MEM % | Diagnóstico |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
        for x in linhas:
            lim = "-" if x["cpu_lim"] is None else f"{x['cpu_lim']:g}"
            thr = "-" if x["thr_pct"] is None else f"{x['thr_pct']:.1f}"
            thrs = "-" if x["thr_s"] is None else f"{x['thr_s']:.1f}"
            mon = " (monitor)" if x["container"] in MONITORES else ""
            L.append(f"| {x['container']} | {x['cpu_avg']:.2f} | {x['cpu_p95']:.2f} | {x['cpu_max']:.2f} | {lim} | "
                     f"{pct(x['util'])} | {thr} | {thrs} | {fmt_mem(x['mem_max'])} | {fmt_mem(x['mem_lim'])} | "
                     f"{pct(x['mem_util'])} | {x['diagnostico']}{mon} |")
        L.append("")
    open(caminho, "w", encoding="utf-8").write("\n".join(L))


def destino(caminho):
    return caminho if os.path.isabs(caminho) else os.path.join(DIR, caminho)


def main():
    args = sys.argv[1:]
    opts = {}
    for flag in ("--csv", "--md"):
        if flag in args:
            i = args.index(flag)
            if i + 1 >= len(args):
                sys.exit(f"{flag} precisa de um nome de arquivo")
            opts[flag] = args[i + 1]
            del args[i:i + 2]
    tags = args or sorted(os.path.basename(p)[:-len(".stats.csv")] for p in glob.glob(f"{DIR}/*.stats.csv"))
    if not tags:
        sys.exit(f"Nenhum *.stats.csv encontrado em {DIR}")
    todas, por_tag = [], {}
    for tag in tags:
        linhas = analisa(tag)
        por_tag[tag] = linhas
        imprime_rodada(tag, linhas)
        todas += linhas
    if len(tags) > 1:
        resumo_geral(todas)
    if "--csv" in opts:
        saida = destino(opts["--csv"])
        with open(saida, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(todas[0].keys()))
            w.writeheader()
            w.writerows(todas)
        print(f"\nCSV gravado em {saida}")
    if "--md" in opts:
        saida = destino(opts["--md"])
        escreve_md(saida, tags, por_tag, todas)
        print(f"Relatório Markdown gravado em {saida}")


if __name__ == "__main__":
    main()
