from app.services.local_transport import container_pairs
from app.services.source_layout import Word


def _row(y, *cells):
    return tuple(Word(text, (left, y, right, y + .01)) for left, right, text in cells)


_HEAD = _row(.20, (.10, .19, "CONTAINER"), (.195, .22, "NO."))
_SIDE = _HEAD + _row(.20, (.25, .29, "SEAL"), (.295, .32, "NO."), (.37, .45, "SIZE/TYPE"))
_STACKED = _HEAD + _row(.215, (.11, .12, "/"), (.13, .17, "SEAL"), (.18, .21, "NO."))


def test_stacked_identifiers_ignore_adjacent_weight_and_package_columns():
    words = (_STACKED + _row(.24, (.025, .08, "21000"), (.11, .21, "ABCU0000101"))
             + _row(.255, (.03, .07, "KG"), (.13, .19, "0010041"))
             + _row(.28, (.01, .08, "22000"), (.11, .21, "XYZU0000202"))
             + _row(.295, (.13, .19, "0010042"), (.28, .34, "15")))
    assert container_pairs(words) == [("ABCU0000101", "0010041"), ("XYZU0000202", "0010042")]


def test_side_by_side_ids_keep_zeros_and_skip_missing_values():
    rows = (_row(.22, (.11, .21, "ABCU0000101"), (.25, .31, "000123"), (.37, .41, "40HC"))
            + _row(.24, (.11, .21, "XYZU0000202"), (.37, .41, "40HC")))
    assert container_pairs(_SIDE + rows) == [("ABCU0000101", "000123")]
    assert container_pairs(_HEAD + rows) == []
    assert container_pairs(rows) == []


def test_conflicting_seals_and_weights_cannot_be_used_as_pairs():
    rows = (_row(.22, (.11, .21, "ABCU0000101"), (.25, .31, "0010041"))
            + _row(.24, (.11, .21, "ABCU0000101"), (.25, .31, "0010042"))
            + _row(.26, (.11, .21, "XYZU0000202"), (.25, .30, "21000"), (.305, .33, "KG")))
    assert container_pairs(_SIDE + rows) == []
    assert container_pairs(_STACKED + _row(.24, (.11, .21, "ABCU0000101"))
                           + _row(.255, (.11, .21, "21000KGS"))) == []
