def test_html_clean_dependency_needed_by_justext_is_installed():
    from lxml.html.clean import Cleaner

    assert Cleaner is not None
