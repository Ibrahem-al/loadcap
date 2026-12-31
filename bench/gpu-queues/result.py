"""What the stand-in trainings wrote down, in one line."""
import collections

now, best, cards, end, oom, order = {}, 0, collections.Counter(), 0, 0, []
for line in open("/srv/t/events"):
    t, name, what, *rest = line.split()
    if what == "start":
        now[name] = 1
        best = max(best, len(now))
        cards[rest[1]] += 1
        order.append(name)
    elif what == "end":
        now.pop(name, None)
        end += 1
    else:
        oom += 1
        order.append(name + "(OOM)")
print("RESULT started %d ended %d out-of-memory %d; most at once %d; per card %s; order %s; still running %s" % (sum(cards.values()), end, oom, best, dict(cards), " ".join(order), list(now)))
