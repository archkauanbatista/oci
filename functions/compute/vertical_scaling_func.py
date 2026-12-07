import io, json, os, re, logging
import oci
from fdk import response

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("vertical_scaling")

MIN_OCPUS = int(os.getenv("MIN_OCPUS", "1"))
MAX_OCPUS = int(os.getenv("MAX_OCPUS", "4"))
MEM_PER_OCPU = int(os.getenv("MEM_PER_OCPU", "8"))   # GB por OCPU
DRY_RUN = os.getenv("DRY_RUN", "false").lower() == "true"


def find_resource_id(body):
    """Procura o OCID da instância nas dimensões do alarme."""
    for meta in body.get("alarmMetaData", []):
        for dim in meta.get("dimensions", []):
            rid = dim.get("resourceId")
            if rid and rid.startswith("ocid1.instance"):
                return rid
    return None


def detect_action(title):
    t = (title or "").lower()
    if re.search(r"scale[-_ ]?up", t):
        return "up"
    if re.search(r"scale[-_ ]?down", t):
        return "down"
    return None


def handler(ctx, data: io.BytesIO = None):
    try:
        body = json.loads(data.getvalue())
    except Exception as e:
        log.error("Payload inválido: %s", e)
        return response.Response(ctx, response_data=json.dumps({"error": "invalid payload"}), status_code=400)

    log.info("Payload recebido: %s", json.dumps(body)[:2000])

    # Ignora a mensagem de volta ao normal (FIRING -> OK)
    msg_type = (body.get("type") or "").upper()
    if msg_type.endswith("TO_OK"):
        return response.Response(ctx, response_data=json.dumps({"status": "ignored", "reason": msg_type}))

    action = detect_action(body.get("title"))
    instance_id = find_resource_id(body)
    if not action or not instance_id:
        log.error("Não foi possível identificar ação (%s) ou instância (%s)", action, instance_id)
        return response.Response(ctx, response_data=json.dumps({"error": "action or instance not found"}), status_code=400)

    signer = oci.auth.signers.get_resource_principals_signer()
    compute = oci.core.ComputeClient(config={}, signer=signer)

    inst = compute.get_instance(instance_id).data
    if not inst.shape_config or not inst.shape_config.ocpus:
        return response.Response(ctx, response_data=json.dumps({"error": "instance has no shape_config"}), status_code=400)

    current = int(inst.shape_config.ocpus)
    target = min(current * 2, MAX_OCPUS) if action == "up" else max(current // 2, MIN_OCPUS)
    log.info("Ação=%s | atual=%s OCPU | alvo=%s OCPU | dry_run=%s", action, current, target, DRY_RUN)

    if target == current:
        return response.Response(ctx, response_data=json.dumps({"status": "no change", "action": action, "current": current}))

    if DRY_RUN:
        return response.Response(ctx, response_data=json.dumps({"status": "dry_run", "action": action, "from": current, "to": target}))

    compute.update_instance(
        instance_id,
        oci.core.models.UpdateInstanceDetails(
            shape_config=oci.core.models.UpdateInstanceShapeConfigDetails(
                ocpus=target, memory_in_gbs=target * MEM_PER_OCPU)))

    return response.Response(ctx, response_data=json.dumps({"status": "updated", "action": action, "from": current, "to": target}))
