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

#include "vtkSlicerCircleRepresentation2D.h"

#include "vtkMRMLMarkupsCircleNode.h"

// VTK includes
#include <vtkActor2D.h>
#include <vtkLineSource.h>
#include <vtkMath.h>
#include <vtkPlane.h>
#include <vtkPolyDataMapper2D.h>
#include <vtkRegularPolygonSource.h>
#include <vtkTextActor.h>
#include <vtkTransformPolyDataFilter.h>

#include <cmath>

namespace
{
// Normals from GetNormalWorld() should match near-exactly when the reslice view is
// driven by the same SetSliceToRASByNTP() call used to place the contour, so these
// only need to tolerate floating-point noise, not genuine ambiguity.
constexpr double NormalAlignmentTolerance = 0.999; 
constexpr double DistanceToleranceMm = 0.001;
}

//------------------------------------------------------------------------------
vtkStandardNewMacro(vtkSlicerCircleRepresentation2D);

//------------------------------------------------------------------------------
vtkSlicerCircleRepresentation2D::vtkSlicerCircleRepresentation2D()
{
  this->CircleSource = vtkSmartPointer<vtkRegularPolygonSource>::New();
  this->CircleSource->SetNumberOfSides(vtkSlicerCircleRepresentation2D::CircleResolution);
  this->CircleSource->GeneratePolygonOff();
  this->CircleSource->GeneratePolylineOn();

  this->CircleWorldToSliceTransformer = vtkSmartPointer<vtkTransformPolyDataFilter>::New();
  this->CircleWorldToSliceTransformer->SetTransform(this->WorldToSliceTransform);
  this->CircleWorldToSliceTransformer->SetInputConnection(this->CircleSource->GetOutputPort());

  this->CircleMapper = vtkSmartPointer<vtkPolyDataMapper2D>::New();
  this->CircleMapper->SetInputConnection(this->CircleWorldToSliceTransformer->GetOutputPort());

  this->CircleActor = vtkSmartPointer<vtkActor2D>::New();
  this->CircleActor->SetMapper(this->CircleMapper);

  this->RadiusSource = vtkSmartPointer<vtkLineSource>::New();

  this->RadiusWorldToSliceTransformer = vtkSmartPointer<vtkTransformPolyDataFilter>::New();
  this->RadiusWorldToSliceTransformer->SetTransform(this->WorldToSliceTransform);
  this->RadiusWorldToSliceTransformer->SetInputConnection(this->RadiusSource->GetOutputPort());

  this->RadiusMapper = vtkSmartPointer<vtkPolyDataMapper2D>::New();
  this->RadiusMapper->SetInputConnection(this->RadiusWorldToSliceTransformer->GetOutputPort());

  this->RadiusActor = vtkSmartPointer<vtkActor2D>::New();
  this->RadiusActor->SetMapper(this->RadiusMapper);
}

//------------------------------------------------------------------------------
vtkSlicerCircleRepresentation2D::~vtkSlicerCircleRepresentation2D() = default;

//------------------------------------------------------------------------------
void vtkSlicerCircleRepresentation2D::PrintSelf(ostream& os, vtkIndent indent)
{
  Superclass::PrintSelf(os, indent);
}

//----------------------------------------------------------------------
void vtkSlicerCircleRepresentation2D::GetActors(vtkPropCollection* pc)
{
  this->CircleActor->GetActors(pc);
  this->RadiusActor->GetActors(pc);
  this->Superclass::GetActors(pc);
}

//----------------------------------------------------------------------
void vtkSlicerCircleRepresentation2D::ReleaseGraphicsResources(vtkWindow* win)
{
  this->CircleActor->ReleaseGraphicsResources(win);
  this->RadiusActor->ReleaseGraphicsResources(win);
  this->Superclass::ReleaseGraphicsResources(win);
}

//----------------------------------------------------------------------
int vtkSlicerCircleRepresentation2D::RenderOverlay(vtkViewport* viewport)
{
  int count = 0;
  if (this->CircleActor->GetVisibility())
  {
    count += this->CircleActor->RenderOverlay(viewport);
  }
  if (this->RadiusActor->GetVisibility())
  {
    count += this->RadiusActor->RenderOverlay(viewport);
  }
  count += this->Superclass::RenderOverlay(viewport);
  return count;
}

//-----------------------------------------------------------------------------
int vtkSlicerCircleRepresentation2D::RenderOpaqueGeometry(vtkViewport* viewport)
{
  int count = 0;
  if (this->CircleActor->GetVisibility())
  {
    count += this->CircleActor->RenderOpaqueGeometry(viewport);
  }
  if (this->RadiusActor->GetVisibility())
  {
    count += this->RadiusActor->RenderOpaqueGeometry(viewport);
  }
  count += this->Superclass::RenderOpaqueGeometry(viewport);
  return count;
}

//-----------------------------------------------------------------------------
int vtkSlicerCircleRepresentation2D::RenderTranslucentPolygonalGeometry(vtkViewport* viewport)
{
  int count = 0;
  if (this->CircleActor->GetVisibility())
  {
    count += this->CircleActor->RenderTranslucentPolygonalGeometry(viewport);
  }
  if (this->RadiusActor->GetVisibility())
  {
    count += this->RadiusActor->RenderTranslucentPolygonalGeometry(viewport);
  }
  count += this->Superclass::RenderTranslucentPolygonalGeometry(viewport);
  return count;
}

//-----------------------------------------------------------------------------
vtkTypeBool vtkSlicerCircleRepresentation2D::HasTranslucentPolygonalGeometry()
{
  if (this->Superclass::HasTranslucentPolygonalGeometry())
  {
    return true;
  }
  if (this->CircleActor->GetVisibility() && this->CircleActor->HasTranslucentPolygonalGeometry())
  {
    return true;
  }
  if (this->RadiusActor->GetVisibility() && this->RadiusActor->HasTranslucentPolygonalGeometry())
  {
    return true;
  }
  return false;
}

// -----------------------------------------------------------------------------
void vtkSlicerCircleRepresentation2D::UpdateFromMRML(vtkMRMLNode* caller, unsigned long event, void* callData /*=nullptr*/)
{
  Superclass::UpdateFromMRML(caller, event, callData);

  this->NeedToRenderOn();

  vtkMRMLMarkupsCircleNode* circleNode = vtkMRMLMarkupsCircleNode::SafeDownCast(this->GetMarkupsNode());
  if (!circleNode || //
      circleNode->GetNumberOfDefinedControlPoints(true) != circleNode->GetRequiredNumberOfControlPoints() || //
      !this->IsDisplayable())
  {
    this->CircleActor->SetVisibility(false);
    this->RadiusActor->SetVisibility(false);
    this->TextActor->SetVisibility(false);
    return;
  }

  this->BuildCircleGeometry();

  // Only show the full circle when the current slice plane coincides with the
  // circle's own plane (matching normal, ~zero offset) - matching normal alignment
  // alone would still pass for any slice whose crossing-line with the circle's plane
  // happens to pass within one radius of the center, which is a whole band of slices,
  // not just the circle's own plane.
  double sliceNormal[3] = { 0.0 };
  this->SlicePlane->GetNormal(sliceNormal);
  vtkMath::Normalize(sliceNormal);

  double circleNormal[3] = { 0.0 };
  circleNode->GetNormalWorld(circleNormal);
  double center[3] = { 0.0 };
  circleNode->GetCenterWorld(center);

  double alignment = std::abs(vtkMath::Dot(sliceNormal, circleNormal));
  double distance = std::abs(this->SlicePlane->DistanceToPlane(center));

  if (alignment < NormalAlignmentTolerance || distance > DistanceToleranceMm)
  {
    // The current slice isn't the circle's own plane - hide it, matching how
    // curve-based contours (Polygon/SplinePolygon) already only show near their plane.
    this->CircleActor->SetVisibility(false);
    this->RadiusActor->SetVisibility(false);
    this->TextActor->SetVisibility(false);
    return;
  }

  this->CircleActor->SetVisibility(true);
  this->CircleActor->SetProperty(this->GetControlPointsPipeline(Unselected)->Property);

  this->RadiusActor->SetVisibility(true);
  this->RadiusActor->SetProperty(this->GetControlPointsPipeline(Unselected)->Property);

  double radiusPointDisplayPosition[3] = { 0.0 };
  this->GetNthControlPointDisplayPosition(1, radiusPointDisplayPosition);
  this->TextActor->SetDisplayPosition(static_cast<int>(radiusPointDisplayPosition[0]), static_cast<int>(radiusPointDisplayPosition[1]));
  this->TextActor->SetVisibility(this->MarkupsDisplayNode->GetPropertiesLabelVisibility());
}

//------------------------------------------------------------------------------
void vtkSlicerCircleRepresentation2D::BuildCircleGeometry()
{
  vtkMRMLMarkupsCircleNode* circleNode = vtkMRMLMarkupsCircleNode::SafeDownCast(this->GetMarkupsNode());
  if (!circleNode)
  {
    return;
  }

  double center[3] = { 0.0 };
  circleNode->GetCenterWorld(center);

  double normal[3] = { 0.0 };
  circleNode->GetNormalWorld(normal);

  double radiusPoint[3] = { 0.0 };
  circleNode->GetNthControlPointPositionWorld(1, radiusPoint);

  this->CircleSource->SetCenter(center);
  this->CircleSource->SetNormal(normal);
  this->CircleSource->SetRadius(circleNode->GetRadiusWorld());

  this->RadiusSource->SetPoint1(center);
  this->RadiusSource->SetPoint2(radiusPoint);
}
