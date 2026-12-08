from pkg.core import work


def test_work_adds_one():
    assert work(1) == 2


def make_numbers():
    return [1, 2, 3]


def test_work_on_every_number_adds_one_to_each_value_in_the_list():
    numbers = make_numbers()
    results = [work(number) for number in numbers]
    assert results == [2, 3, 4]
    assert all(result - number == 1 for result, number in zip(results, numbers, strict=True))
