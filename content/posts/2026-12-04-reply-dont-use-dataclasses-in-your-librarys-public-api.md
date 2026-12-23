---
title: "Reply: Don't use dataclasses in your library's public API"
date: 2026-12-04T22:39:29+13:00
slug: "reply-dont-use-dataclasses-in-your-librarys-public-api"
draft: false
categories:
  - "Python"
  - "Work"
---
*(Post theme: [I Fought the Law by The Clash](https://music.apple.com/nz/album/i-fought-the-law/647980186?i=647981479&l=en-GB))*

Back in July, my colleague James Garner wrote a post on the Charmhub Discourse, [Don't use dataclasses in your library's public API](https://discourse.charmhub.io/t/don-t-use-dataclasses-in-your-library-s-public-api/20630). The short version of his argument is that a dataclass commits you to a lot more public API than you probably realise: field order leaks out through `dataclasses.astuple()`, adding an optional field changes what `astuple()` (and `asdict()`) return, and you can't ever quietly swap a dataclass for a plain class, because `dataclasses.is_dataclass()` will give the game away. His recommendation is to keep dataclasses for prototypes and internals, and write plain classes for anything public, since (in the LLM era) the extra keystrokes are cheap.

I've been meaning to reply since then (actually, since before then, from when I was reviewing a draft of the post; I kept putting it off, but the subject has come up again, so...), because I disagree with the conclusion. I don't disagree with all of it, though: it's easy enough to miss what using a dataclass gives you as a (committed) API, and I think there are real problems with how dataclasses work in Python. But I don't think "don't use them (externally)" follows from either of those. Most of the problems are with the functions in the `dataclasses` module (`astuple()`, `is_dataclass()`, `fields()`, and so on) rather than with the classes. If those functions didn't exist, I think using dataclasses in a public API would be mostly ok.

## Dataclasses aren't duck-typed

This is what bothers me most, and I think it's the real root of James's strongest point, that you can't ever stop being a dataclass. `len()` calls `__len__`, `copy.copy()` calls `__copy__`, and `pickle` has `__reduce__` and `__getstate__`. If you want to replace one class with another, you implement the protocol and callers don't know the difference. The dataclasses functions (`fields()`, `asdict()`, `astuple()`, `replace()`, and `is_dataclass()`) don't work that way: they all check for `__dataclass_fields__`. James says that you'd have to lie to them, and he's right, but it's not an easy lie to tell, either. `__dataclass_fields__` isn't in the `dataclasses` documentation, and filling it with the objects you get from `dataclasses.field()` isn't enough:

```python
class Fake:
    __dataclass_fields__ = {"foo": dataclasses.field()}

    def __init__(self, foo):
        self.foo = foo
```

```python
>>> dataclasses.is_dataclass(Fake(1))
True
>>> dataclasses.asdict(Fake(1))
{}
```

(The decorator also sets the name and a private `_field_type` on each field, so you'd have to do that too.)

It doesn't have to be like that. Python 3.13 added [`copy.replace()`](https://docs.python.org/3/library/copy.html#copy.replace), which calls a `__replace__` method, and dataclasses implement it. A plain class can too:

```python
class P:
    def __init__(self, *, foo):
        self._foo = foo

    def __replace__(self, **changes):
        return type(self)(**({"foo": self._foo} | changes))
```

```python
>>> copy.replace(P(foo=1), foo=2)._foo
2
>>> dataclasses.replace(P(foo=1), foo=2)
TypeError: replace() should be called on dataclass instances
```

If `asdict()` and `astuple()` worked the same way (`namedtuple` already has an `_asdict()` method, after all), then migrating from a dataclass to a plain class would mostly be a matter of implementing the right methods. Unfortunately, ops still supports Python 3.10, so we can't even use `copy.replace()` yet.

## Other things I'd change

The argument type and the attribute type are the same thing. If you want to accept any `Iterable[str]` but store a `frozenset[str]`, there isn't a clean way to do that. You end up with `InitVar` and `__post_init__`, or a custom `__init__`. I wrote [the ops PR that James mentions](https://github.com/canonical/operator/pull/2331), which added custom `__init__` methods back to a lot of the Scenario state classes for exactly this reason. (In the PR description I said that I'm "not convinced it's too much work to maintain", and I still think that, but it is more work.)

Fields are positional by default. I think `kw_only` should have been the default (and it only arrived in Python 3.10, so for a long time it wasn't even an option). Positional fields leak their order through `__init__`, and also through `__match_args__`, which James didn't mention, and which strengthens his argument: anyone writing `case Repo(name, url):` is depending on the field order. (Although I don't like match/case anyway.)

Frozen dataclasses are awkward. If you want to set a derived attribute in `__post_init__`, you need `object.__setattr__(self, ...)`, which is a hack. In [Scenario](https://pypi.org/project/ops-scenario/) there is a *lot* of `object.__setattr__`, but I do think there's a clean solution there we just haven't implemented (a mutable object used during the mocking run, frozen at the end). So it's an extreme example, not a fair one, but it's still not great.

## Plain classes leak too

So there's plenty that I'd change, but I don't think that switching to plain classes gets you out of the problem. [Hyrum's Law](https://www.hyrumslaw.com/) says that with enough users, every observable behaviour of your API will be depended on by somebody. James's examples are really examples of Hyrum's Law, and it applies just as much to a plain class. Here's the one he suggests, with the `__repr__` left out:

```python
class D:
    def __init__(self, foo: Iterable[int]):
        self._foo = tuple(foo)

    @property
    def foo(self) -> Sequence[str]:
        return self._foo
```

```python
>>> vars(D([1, 2]))
{'_foo': (1, 2)}
```

If you add a second attribute, `vars()` returns something different, which is exactly the "adding an optional field is breaking" problem, just with a different function. If you rename `_foo` to `_items`, anyone who pickled a `D` can still unpickle it, but gets an `AttributeError` as soon as they use `.foo`, because the pickle has the old attribute name in it.

Python has always handled this with documentation and convention rather than enforcement: a leading underscore doesn't stop anyone from using `_foo`, it tells them that they're on their own if they do. I don't think a library has to treat every introspection trick as a semver promise. If someone unpacks `astuple()` on one of your classes, they've chosen to rely on something you never said was stable, in the same way as they would be if they used a private attribute.

What a library should do is say what *is* the promise. "These attributes, these constructor arguments (keyword-only), equality, and `dataclasses.replace()`" is a perfectly reasonable compatibility statement, and one you can make about a dataclass.

## Keystrokes were never the expensive part

James argues that the plain class is "a little more verbose to write", but that with code generation as cheap as it is now, that's a worthwhile trade. I agree that writing it is cheap. Reading it isn't, and someone has to review every line of it, and then maintain it.

`D` doesn't have an `__eq__`, so `D([1]) == D([1])` is `False`, and the property is annotated as returning `Sequence[str]` when it holds `int`s. I'm sure that's a typo, but that's sort of my point: the boilerplate is where these bugs live. Every time you add an attribute to a plain class, you need to remember to update `__init__`, the property, `__repr__`, `__eq__`, and `__hash__`. A dataclass keeps those in sync for you.

We've tried this in ops. When we designed the Scenario 7 API we originally had a custom `__init__` for each of the state classes, and we dropped them because they felt busy and were a lot of maintenance. Pietro [summarised James's post](https://discourse.charmhub.io/t/don-t-use-dataclasses-in-your-library-s-public-api/20630/2) as "if you want stability, write boring, boilerplaty code". I'm a fan of 'boring' code, but boilerplate isn't boring when you have to check it's correct.

## Being a dataclass is a feature

Several of the things that James would rather not commit to are things that users want. In ops, we [tell charmers to use `dataclasses.replace()`](https://github.com/canonical/operator/blob/73a000a27349ddd8056f443abb76da3c5c5fb28d/docs/howto/write-unit-tests-for-a-charm.md#L194) to modify Scenario state in unit tests:

```python
new_relation = dataclasses.replace(relation, local_app_data=new_local_app_data)
new_state = dataclasses.replace(state_out, relations={new_relation})
```

We made that part of the API deliberately. The state objects are frozen, so the way to change one is to make a modified copy, and it's the same function for every state class. If they were plain classes, we'd have to write (and document, and test) our own equivalent.

## So, should you use them?

I think it depends on the class. For something that really is a record (a bundle of values, with equality defined by those values, and no particular behaviour of its own) a dataclass is the right tool, including in a public API. Make it `kw_only=True`, make it `frozen=True` if it should be immutable, and document what you're committing to (and, if you like, that the order of `astuple()` isn't part of that). The Scenario state classes are like this, and I think they're better for being dataclasses, even with the custom `__init__` methods some of them now have.

If the constructor arguments and the attributes are significantly different, or the class has real behaviour, or you can see its shape changing in ways that don't fit fields with defaults, then a plain class is probably better, and you should write the `__eq__` and `__hash__` (and probably get someone to check them). If you don't foresee this, then at least it should be a relatively small breaking change in the next major.
