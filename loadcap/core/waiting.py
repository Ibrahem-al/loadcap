"""What a queued lease waits for: its place in the queue, what is free, and which jobs hold the rest."""


class WaitingMixin(object):
    """The extra fields of queued leases in GET /leases (`loadcap run` prints them while it waits)."""

    def explain_waits(self, rows):
        """rows: the granted and queued leases. Adds to each queued Mac lease position, free ({ram_gb, cpu_cores}: what
        a new lease could get now, after the headroom, promised memory and the caps) and held_by (the granted Mac
        leases, the largest first: {job_id, label, since, cpu_cores, ram_gb})."""
        waiting = [l for l in rows if l["status"] == "queued"]
        if not waiting:
            return rows
        place = {q["id"]: q["position"] for q in self.queue()}
        for l in waiting:
            l["position"] = place.get(l["id"])
        if not any(l["backend"] == "mac" for l in waiting):
            return rows
        st = self.settings()
        held = [l for l in rows if l["status"] == "granted" and l["backend"] == "mac"]
        ram = self.mac["ram_available_gb"] - st["ram_headroom_gb"] - sum(self._promised_gb(g) for g in held)
        if st["max_ram_gb"]:
            ram = min(ram, st["max_ram_gb"] - sum(g["ram_gb"] or 0 for g in held))
        cpu = min(self.mac["cores"], st["max_cpu_cores"] or self.mac["cores"]) - sum(g["cpu_cores"] or 0 for g in held)
        free = {"ram_gb": round(max(0.0, ram), 1), "cpu_cores": max(0, cpu)}
        by = []
        for g in sorted(held, key=lambda g: (-(g["ram_gb"] or 0), g["created_at"])):
            j = self.job(g["job_id"], must=False) if g["job_id"] else None
            by.append({"job_id": g["job_id"], "label": j["label"] if j else None, "since": g["granted_at"],
                       "cpu_cores": g["cpu_cores"], "ram_gb": g["ram_gb"]})
        for l in waiting:
            if l["backend"] == "mac":
                l.update(free=free, held_by=by)
        return rows
