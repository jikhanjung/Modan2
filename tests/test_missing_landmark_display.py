"""Objects with missing landmarks and no image or 3D model can be shown.

Without an image, the viewers scale to the landmarks. They compared the None of a
missing coordinate with a number, so selecting or opening such an object failed.
"""

import pytest

import MdModel
import MdUtils as mu
from dialogs.object_dialog import ObjectDialog

POINTS = {2: ["10\t20", "30\t40", "50\t10", "70\t90"], 3: ["1\t2\t3", "4\t5\t9", "7\t1\t2", "3\t8\t4"]}
GAPS = ["middle", "first", "one-axis", "all-but-one", "all"]


@pytest.fixture(params=[2, 3], ids=["2d", "3d"])
def dimension(request):
    return request.param


@pytest.fixture(params=GAPS)
def dataset(request, mock_database, dimension):
    rows = list(POINTS[dimension])
    missing = "\t".join(["Missing"] * dimension)
    if request.param == "middle":
        rows[2] = missing
    elif request.param == "first":
        rows[0] = missing
    elif request.param == "one-axis":
        rows[1] = "\t".join(["5"] + ["Missing"] * (dimension - 1))
    else:
        rows = [missing] * 4
        if request.param == "all-but-one":
            rows[1] = POINTS[dimension][1]
    dataset = MdModel.MdDataset.create(dataset_name="D", dataset_desc="", dimension=dimension)
    for i in range(3):
        MdModel.MdObject.create(dataset=dataset, object_name=f"o{i}", sequence=i, landmark_str="\n".join(rows))
    return dataset


def _draw(viewer, dimension):
    viewer.updateGL() if dimension == 3 else viewer.grab()


def test_it_can_be_selected_in_the_main_window(main_window, dataset, dimension):
    main_window.load_dataset()
    main_window.select_dataset(dataset)
    viewer = main_window.object_view_2d if dimension == 2 else main_window.object_view_3d
    viewer.show()
    main_window.show_object(dataset.object_list[0])
    _draw(viewer, dimension)


def test_it_can_be_opened_in_the_object_dialog(qtbot, dataset):
    dialog = ObjectDialog(parent=None)
    qtbot.addWidget(dialog)
    dialog.set_dataset(dataset)
    dialog.set_object(dataset.object_list[0])
    dialog.show()
    _draw(dialog.object_view, dataset.dimension)
    assert dialog.edtLandmarkStr.rowCount() == 4


def test_the_range_leaves_out_missing_coordinates():
    landmarks = [[None, None], [3.0, None], [1.0, 7.0]]
    assert mu.coordinate_range(landmarks, 0) == (1.0, 3.0)
    assert mu.coordinate_range(landmarks, 1) == (7.0, 7.0)
    assert mu.coordinate_range(landmarks, 2) is None
