"""Strict, local evidence for the remaining batches. No approximate changes are imported."""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
from itertools import product

from tools import legacy_compare_sparse_secondary as secondary

match,rec,trial=secondary.match,secondary.rec,secondary.trial
VERSION=1
REPEATED="重复次数不同，主配方直接通过"
COMMON="多个主实验均能证实同一异常"
RESTORED="配方起点发生过裁剪"
TAIL=("best quality","amazing quality","very aesthetic","absurdres")


def reduced(words,tag):
    """Remove at most one of two literal copies, without touching any weights."""
    if words.count(tag)!=2:
        return [words]
    return [words[:j]+words[j+1:] for j,t in enumerate(words) if t==tag]


def transitions(before,after,tag):
    return {tuple((a,b) for a,b,_,_ in trial.review.blocks(x,y))
            for x,y in product(reduced(before,tag),reduced(after,tag))}


def repeated(subject,control,source):
    """A missing operation is admissible only when its sole effect was removing a duplicate."""
    if len(subject)!=len(control):
        return
    a,x=match.words(subject[source]),match.words(control[source])
    before,original=Counter(a),Counter(x)
    word=None
    for j,(left,right) in enumerate(zip(subject,control,strict=True)):
        if j==source:
            continue
        b,y=match.words(left),match.words(right)
        after,other=Counter(b),Counter(y)
        delta=after+original
        delta.subtract(before+other)
        changes=[w for w,v in delta.items() if v]
        if not changes:
            if match.edits([subject[source],left],["",""])!=match.edits([control[source],right],["",""]):
                return
            continue
        if len(changes)!=1 or word and word!=changes[0]:
            return
        word=changes[0]
        occurrences=before[word],after[word],original[word],other[word]
        if (max(occurrences)!=2 or abs(delta[word])!=1 or
                int(bool(after[word]))-int(bool(before[word]))!=int(bool(other[word]))-int(bool(original[word]))):
            return
        if not any(transitions(a,b,word)&transitions(x,y,word)):
            # If removing the duplicate leaves no other effective edit, it
            # could itself be the purpose of the comparison.
            return
    return word


def duplicate_projection(left,right):
    """Fast necessary condition on the two observed signed vectors."""
    if tuple(v[:2] for v in left)!=tuple(v[:2] for v in right):
        return False
    word=None
    for x,y in zip(left,right,strict=True):
        if x[2]==y[2]:
            continue
        a,b=dict(x[2]),dict(y[2])
        for w in a.keys()|b.keys():
            if a.get(w)!=b.get(w):
                if word and word!=w:
                    return False
                word=w
    return bool(word)


def ordered_subset(a,b):
    """Return only extra copies in a. All other words in b must be in order."""
    if len(b)>=len(a):
        return
    delta=Counter(a)-Counter(b)
    if delta.total()!=len(a)-len(b) or any(a.count(w)!=2 or b.count(w)!=1 for w in delta):
        return
    it=iter(a)
    if all(w in it for w in b):
        return list(delta)


def repeated_block(base,predicted,actual):
    """Several original words can be de-duplicated in a single pass."""
    x,a,b=map(match.tokens,(base,predicted,actual))
    if not 1<=len(a)-len(b)<=4:
        return
    terms=ordered_subset(a,b)
    if not terms or not all(w in x for w in terms):
        return
    if tuple(dict.fromkeys(a))==b and trial.streams.tokens(",".join(a))>=225:
        return dict(reason="长度触发重复词去重",word=", ".join(terms))
    if len(terms)>1 and all(x.count(w)==2 for w in terms):
        return dict(reason="底图多处重复词去重",word=", ".join(terms))


def quality_tail(base,predicted,actual):
    x,a,b=map(match.tokens,(base,predicted,actual))
    if not 1<=len(a)-len(b)<=3 or b!=a[:len(b)] or x[-4:]!=TAIL:
        return
    # A terminal quality block can already have lost its final duplicated tag.
    if not any(a[-n:]==TAIL[:n] and len(a)-len(b)<n for n in (4,3,2)):
        return
    dropped=a[len(b):]
    if all(a.count(w)==2 for w in dropped):
        return dict(reason="末尾重复质量词缺失",word=", ".join(dropped))
    size=trial.streams.tokens(",".join(a))
    if size>=225:
        return dict(reason="长提示词末尾质量词缺失",word=", ".join(dropped),tokens=size)


@lru_cache(3000)
def action(source,target):
    sample=dict(slots=[0,1],samples=[dict(images=[source,target])])
    return trial.review.action_tags(sample,0,1,trial.review.ACTION_ROOT,source=0)


def node_context(candidate,tags):
    """Check the original action node, allowing an earlier prefix to consume other tags."""
    reason,word,at,larger=candidate
    if proof:=match.node_proof(candidate,tags):
        return proof
    if tags.count(word.lower())!=1:
        return
    j=tags.index(word.lower())
    prefix={w.lower() for w in larger[:max(0,at-j)]}
    sub=tuple(w for w in tags if w==word.lower() or w not in prefix)
    return match.node_proof((reason,word,at,larger),sub)


def node_residual(base,predicted,actual,source_url,target_url):
    """A changed style prefix can expose a previously suppressed term in the action node."""
    x,a,b=map(match.words,(base,predicted,actual))
    if a==b or abs(len(a)-len(b))>4:
        return
    candidate=match.node_difference(base,predicted,actual)
    if candidate:
        name,tags=action(source_url,target_url)
        if tags and (evidence:=node_context(candidate,tags)):
            return dict(evidence,action=name)
    # The style now emits the same tag AFTER the action instead of before
    # it. If de-duplication fired, the earlier action copy wins.
    if len(b)>len(a)+1:
        return
    before,after=Counter(a),Counter(b)
    if (after-before).total()>1:
        return
    added=after-before
    if added:
        word=next(iter(added))
        stem=match.core(word)
        if (len(b)!=len(a)+1 or not stem or not any(match.core(w)==stem for w in x)
                or not any(match.core(w)==stem and w!=word for w in a)):
            return
        candidates=[word]
    else:
        if any(before[w]!=2 or after[w]!=1 for w in before-after):
            return
        candidates=[w for w in x if before[w]==after[w]==1 and match.core(w)
                    and a.index(w)!=b.index(w) and x.index(w)!=a.index(w)]
    for w in candidates:
        for pos,t in enumerate(b):
            if t!=w:
                continue
            if added:
                if b[:pos]+b[pos+1:]!=a:
                    continue
                reason="动作节点保留另一权重的同词"
            else:
                if a.index(w)<=pos:
                    continue
                # Reintroduce only the action term and run the historical
                # cleanup. No general reordering or arbitrary overrides.
                expanded=a[:pos]+(w,)+a[pos:]
                if tuple(dict.fromkeys(expanded))!=b or not match.repair(",".join(expanded),actual):
                    continue
                reason="动作词先出现，去重后移位"
            name,tags=action(source_url,target_url)
            if tags and (evidence:=node_context((reason,w,pos,b),tags)):
                return dict(evidence,action=name)


def explain(item,order,src,j,predicted,actual,base,legacy,bracket):
    if info:=match.correction(item,order,src,j,predicted,actual,base,legacy):
        return info
    if not bracket or not legacy:
        return
    return (secondary.extra(base,predicted,actual) or repeated_block(base,predicted,actual)
            or quality_tail(base,predicted,actual)
            or node_residual(base,predicted,actual,item["urls"][order[src]],item["urls"][order[j]]))


def residuals(j,predicted,actual):
    # Identify concrete anomalies independently of which plan predicted them.
    left,right=Counter(match.words(predicted)),Counter(match.words(actual))
    return {(j,w,right[w]-left[w]) for w in left.keys()|right.keys() if left[w]!=right[w]}


def restore_source(source,proposed,actual):
    """Infer one missing block only from intact sibling columns at the exact same boundary."""
    original=match.tokens(source)
    additions=set()
    for a,b in zip(proposed,actual,strict=True):
        short,long=match.tokens(a),match.tokens(b)
        if short==long:
            continue
        width=len(long)-len(short)
        if not 0<width<=9:
            return
        j=next((i for i,t in enumerate(short) if t!=long[i]),len(short))
        block=long[j:j+width]
        if short[j:]!=long[j+width:] or not all(w in secondary.MASK or w in original for w in block):
            return
        # Require one unique position bounded by two actually observed neighbours.
        left,right=short[max(0,j-2):j],short[j:j+2]
        possible=[i for i in range(len(original)+1)
                  if (i==len(original))==(j==len(short)) and (i==0)==(j==0)
                  and original[max(0,i-2):i]==left and original[i:i+2]==right]
        if len(possible)!=1 or len(left)+len(right)<2:
            return
        additions.add((possible[0],block))
    if len(additions)!=1:
        return
    i,block=additions.pop()
    full=", ".join(original[:i]+block+original[i:])
    info=match.repair(full,source)
    if not info:
        return
    return full,dict(info,reason=RESTORED,method=info["reason"],word=", ".join(block),position=i+1)
