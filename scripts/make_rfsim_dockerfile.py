from pathlib import Path
import re
import sys


def replace(text, old, new):
    if old not in text:
        raise RuntimeError(old)
    return text.replace(old, new, 1)


source = Path(sys.argv[1]).read_text(encoding="utf-8")
source = replace(source, "./build_oai -I -w USRP --install-optional-packages", "./build_oai -I")
source = replace(source, "--eNB --gNB --RU --UE --nrUE", "--gNB --nrUE")
source = replace(source, '--build-lib "telnetsrv enbscope uescope nrscope"', "--build-lib telnetsrv")
source = "\n".join(line for line in source.split("\n") if not any(option in line for option in (
    "-w USRP -t Ethernet", "--build-e2", "OAI_VRTSIM_TAPS_CLIENT", "liboai_eth_transpro.so", "liboai_usrpdevif.so",
)))
source = replace(source, "--build-tool-opt -k10", '--build-tool-opt "-j12 -k10"')
source = replace(source, " ran_build/build/nr-cuup ran_build/build/oairu", "")
source, n = re.subn(r"^RUN \\\n    --mount=type=cache,target=/root/\.cache/ccache/ \\\n    mkdir -p openair2/E2AP/flexric/build.*?(?=\n# ─── Stage 3)", "", source, count=1, flags=re.M | re.S)
assert n == 1
source, n = re.subn(r"^# UHD\n.*?(?=^# Lua schedulers)", "RUN ldconfig\n\n", source, count=1, flags=re.M | re.S)
assert n == 1
source += """
FROM oai-gnb AS oai-nr-ue
RUN apt-get update && apt-get install -y --no-install-recommends liblapacke arping && rm -rf /var/lib/apt/lists/*
COPY --from=ran-build /oai-ran/cmake_targets/ran_build/build/nr-uesoftmodem /opt/oai-nr-ue/bin/
COPY --from=ran-build /oai-ran/cmake_targets/ran_build/build/libtelnetsrv_ciUE.so /usr/local/lib/
COPY oai/docker/scripts/nr_ue_entrypoint.sh /opt/oai-nr-ue/bin/entrypoint.sh
RUN mkdir -p /opt/oai-nr-ue/etc && ldconfig
WORKDIR /opt/oai-nr-ue
ENTRYPOINT ["/tini", "-v", "--", "/opt/oai-nr-ue/bin/entrypoint.sh"]
CMD ["/opt/oai-nr-ue/bin/nr-uesoftmodem"]
"""
Path(sys.argv[2]).write_text(source, encoding="utf-8", newline="\n")
