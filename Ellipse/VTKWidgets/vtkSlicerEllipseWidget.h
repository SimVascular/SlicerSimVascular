/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#ifndef __vtkSlicerEllipseWidget_h
#define __vtkSlicerEllipseWidget_h

#include "vtkSlicerEllipseModuleVTKWidgetsExport.h"

#include <vtkSlicerMarkupsWidget.h>

class vtkMRMLMarkupsEllipseNode;

/// Widget for an Ellipse markup (3 control points: center, first axis point, second
/// axis point). Only the first 2 points are placed interactively (2-click feel,
/// identical to Circle); the 3rd is auto-added perpendicular to the first axis the
/// moment the 2nd is confirmed, and can be freely dragged afterward to reshape the
/// ellipse - see PlacePoint().
class VTK_SLICER_ELLIPSE_MODULE_VTKWIDGETS_EXPORT vtkSlicerEllipseWidget : public vtkSlicerMarkupsWidget
{
public:
  static vtkSlicerEllipseWidget* New();
  vtkTypeMacro(vtkSlicerEllipseWidget, vtkSlicerMarkupsWidget);

  void CreateDefaultRepresentation(vtkMRMLMarkupsDisplayNode* markupsDisplayNode, vtkMRMLAbstractViewNode* viewNode, vtkRenderer* renderer) override;

  /// Create instance of the markups widget
  virtual vtkSlicerMarkupsWidget* CreateInstance() const override;

  /// Places the control point. Once the first axis point (control point 1, the
  /// last point placed interactively) has been placed, captures the current view's
  /// plane normal and auto-adds the second axis point (control point 2)
  /// perpendicular to the first axis at the same length, completing the node's
  /// RequiredNumberOfControlPoints=3 without a 3rd click.
  bool PlacePoint(vtkMRMLInteractionEventData* eventData) override;

  /// While the first axis point is being live-previewed (mouse moved but not yet
  /// clicked to confirm), keeps capturing the current view's plane normal on every
  /// move, so the 3D representation's orientation tracks live instead of only
  /// snapping to the right plane once PlacePoint() fires on the final click.
  bool ProcessMouseMove(vtkMRMLInteractionEventData* eventData) override;

protected:
  vtkSlicerEllipseWidget();
  ~vtkSlicerEllipseWidget() override;

  /// Captures the current view's plane normal (slice normal in 2D views, camera
  /// view-plane normal in 3D views) into ellipseNode's Normal.
  void CaptureNormalFromCurrentView(vtkMRMLMarkupsEllipseNode* ellipseNode);

  /// Computes a point perpendicular to (p1 - center), in the plane of
  /// ellipseNode's current Normal, at the same distance from center as p1, and
  /// appends it to ellipseNode as a fully-defined control point.
  void AddPerpendicularSecondAxisPoint(vtkMRMLMarkupsEllipseNode* ellipseNode);

  /// Duplicates the tail of the base class's PlacePoint() - exiting place mode once
  /// the node's required control points are all defined - since our 3rd point is
  /// added programmatically (via AddPerpendicularSecondAxisPoint(), not through the
  /// base class's own PlacePoint()), so its own end-of-placement check never runs
  /// for that point.
  void EndPlacementIfRequiredPointsReached(vtkMRMLMarkupsEllipseNode* ellipseNode);

private:
  vtkSlicerEllipseWidget(const vtkSlicerEllipseWidget&) = delete;
  void operator=(const vtkSlicerEllipseWidget) = delete;
};

#endif
